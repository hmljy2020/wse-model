#pragma once
#include "channel.hpp"
#include "soc_intf.h"
#include <cstring>
#include <sstream>

// The two SSM interfaces share one Port. PV touches the DUT storage directly.
// Timed H/V operations use lane credits and match replies by transaction ID.
struct SocEndpoint final : soc_intf, CommandChannel {
  explicit SocEndpoint(Port &port) : CommandChannel(port) {}

  bool pv_read(void *bytes, uint64_t addr, uint32_t n) override {
    if (addr >= SRAM || n > SRAM - addr)
      return false;
    p.read(bytes, addr, n);
    return true;
  }
  bool pv_write(const void *bytes, uint64_t addr, uint32_t n) override {
    if (addr >= SRAM || n > SRAM - addr)
      return false;
    p.write(bytes, addr, n);
    return true;
  }
  uint64_t get_base_addr(uint32_t) override { return 0; }
  uint32_t get_port_id(uint64_t addr) override { return (addr / 128) % 2; }
  bool can_send_req(const soc_send_msg_t &m) override {
    auto &l = p.hv.at(m.port_id);
    bool ready = l.lastSend != p.clock.cores &&
                 l.tx.space(p.clock.cores, p.cfg.depth) &&
                 l.reserved < p.cfg.depth;
    if (!ready)
      ++p.stalls;
    return ready;
  }
  uint32_t send_channel(const soc_send_msg_t &m) override {
    const bool global = m.addr >= GlobalBase;
    const auto peer = global ? (m.addr - GlobalBase) / Window : p.id;
    const auto dst = global ? (m.addr - GlobalBase) % Window : m.addr;
    require(m.src_id == p.id && m.txn_id && m.size && m.size <= 256 &&
                m.port_id == get_port_id(m.addr) &&
                m.type == (m.is_read ? SOC_BUS_OP::RREQ : SOC_BUS_OP::WDAT),
            "invalid H/V request");
    if (peer >= p.peers || dst > SRAM - m.size) {
      std::ostringstream s;
      s << "unmapped timed address 0x" << std::hex << m.addr
        << " size=" << std::dec << m.size;
      throw std::runtime_error(s.str());
    }
    require(can_send_req(m), "H/V request without grant");
    Transaction t{m.addr, m.src_id,       m.txn_id,      m.port_id,
                  m.size, unsigned(peer), unsigned(dst), m.is_read};
    t.issued = p.clock.tick;
    if (m.is_read) {
      ++p.reads;
      p.readBytes += m.size;
    } else {
      require(m.data, "WDAT without data");
      std::memcpy(t.data.data(), m.data, m.size);
      std::memcpy(t.enables.data(), m.byte_mask, sizeof m.byte_mask);
      ++p.writes;
      for (unsigned i = 0; i < m.size; i++)
        p.writeBytes += (t.enables[i / 64] >> (i % 64)) & 1;
    }
    auto &l = p.hv[m.port_id];
    require(p.live.emplace(t.txn, t).second, "duplicate live transaction");
    l.tx.push(p.clock.cores + p.cfg.latency - 1, t);
    ++l.reserved;
    l.lastSend = p.clock.cores;
    return t.txn;
  }
  uint32_t send_br_channel(const soc_send_msg_t &) override {
    throw std::logic_error("unsupported broadcast");
  }
  bool has_pop_req(const soc_recv_msg_t &m) override {
    auto t = p.hv.at(m.port_id).rx.front(p.clock.cores);
    return t && m.type == (t->read ? SOC_BUS_OP::RDAT : SOC_BUS_OP::WRSP);
  }
  uint32_t recv_channel(soc_recv_msg_t *m) override {
    require(m && has_pop_req(*m), "missing H/V response");
    auto &l = p.hv[m->port_id];
    const auto &t = *l.rx.front(p.clock.cores);
    if (t.read) {
      require(m->data && m->size >= t.size, "short read buffer");
      std::memcpy(m->data, t.data.data(), t.size);
    }
    m->size = t.size;
    m->src_id = t.src;
    m->txn_id = t.txn;
    m->addr = t.address;
    m->is_read = t.read;
    p.latencyTicks += p.clock.tick - t.issued;
    l.rx.pop(p.clock.cores);
    --l.reserved;
    require(p.live.erase(m->txn_id) == 1, "duplicate reply");
    ++p.replies;
    return m->txn_id;
  }
};
