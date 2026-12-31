#include "drive.hpp"
#include "interfaces/fabric.hpp"
#include <bit>
#include <cstring>
namespace dut {
namespace {
Packet packet(const Transaction *m) {
  Packet t{};
  if (!m)
    return t;
  t.x = Bits<3>(m->peer % Fabric::columns());
  t.y = Bits<3>(m->peer / Fabric::columns());
  t.source = Bits<32>(m->src);
  t.txn = Bits<32>(m->txn);
  t.kind = Bits<3>(m->read ? PacketKind::Read : PacketKind::Write);
  t.dst = Bits<27>(m->dst);
  t.length = Bits<11>(m->size);
  static_assert(std::endian::native == std::endian::little);
  if (!m->read) {
    for (unsigned i = 0; i < 4; ++i)
      t.enables.setWord(i, m->enables[i]);
    for (unsigned i = 0; i < m->size; i += 8) {
      uint64_t word = 0;
      std::memcpy(&word, m->data.data() + i, std::min(m->size - i, 8u));
      t.data.setWord(i / 8, word);
    }
  }
  return t;
}
wse::command::Command encode(const Command &c) {
  return {Bits<4>(c.op),
          Bits<2>(c.tid),
          Bits<8>(c.tag),
          Bits<27>(c.src),
          Bits<27>(c.dst),
          Bits<3>(c.peer % Fabric::columns()),
          Bits<3>(c.peer / Fabric::columns()),
          Bits<18>(c.length),
          Bits<2>(c.counter),
          Bits<32>(c.target),
          Bits<2>(c.spr),
          Bits<4>(c.mask),
          Bits<3>(c.slot),
          Bits<18>(c.rows),
          Bits<27>(c.srcStride),
          Bits<27>(c.dstStride)};
}
void reply(Port &p, const Packet &t) {
  auto &m = p.live.at(t.txn.value());
  require(t.source.value() == p.id &&
              t.kind.value() ==
                  (m.read ? PacketKind::Data : PacketKind::WriteAck) &&
              t.dst.value() == m.dst && t.length.value() == m.size,
          "bad H/V reply");
  if (m.read) {
    for (unsigned i = 0; i < m.size; i += 8) {
      auto word = t.data.word(i / 8);
      std::memcpy(m.data.data() + i, &word, std::min(m.size - i, 8u));
    }
  }
  auto &q = p.hv[m.port].rx;
  require(q.space(p.clock.cores, p.cfg.depth), "H/V response without credit");
  q.push(p.clock.cores + 1, m);
}
class Compute final : public NodeModel {
  mutable node_dut dut;

public:
  Compute() {
    node_dut::Inputs in{};
    in.p = wire(wse::node::Inputs{});
    tick(dut, in, true);
  }
  void read(void *b, uint32_t addr, size_t n) const override {
    require(addr <= SRAM && n <= SRAM - addr, "PV read range");
    auto dst = static_cast<uint8_t *>(b);
    while (n) {
      auto word = dut.pv_row((addr / 128) % 4, addr / 512).word(addr % 128 / 8);
      auto k = std::min<size_t>(n, 8 - addr % 8);
      std::memcpy(dst, reinterpret_cast<uint8_t *>(&word) + addr % 8, k);
      dst += k;
      addr += k;
      n -= k;
    }
  }
  void write(const void *b, uint32_t addr, size_t n) override {
    require(addr <= SRAM && n <= SRAM - addr, "PV write range");
    auto src = static_cast<const uint8_t *>(b);
    while (n) {
      auto &line = dut.pv_row((addr / 128) % 4, addr / 512);
      auto word = line.word(addr % 128 / 8);
      auto k = std::min<size_t>(n, 8 - addr % 8);
      std::memcpy(reinterpret_cast<uint8_t *>(&word) + addr % 8, src, k);
      line.setWord(addr % 128 / 8, word);
      src += k;
      addr += k;
      n -= k;
    }
  }
  Status step(Port &p, Pins &pins, unsigned start) override {
    wse::node::Inputs v{};
    v.node = Bits<32>(p.id);
    v.wide = Bits<1>(Fabric::columns() == 8);
    if (p.cmd && !p.submitted)
      v.cmd = encode(*p.cmd);
    v.start = Bits<8>(start);
    v.take = Bits<1>(p.responseReady && !p.completion);
    v.h = packet(p.hv[0].tx.front(p.clock.cores));
    v.v = packet(p.hv[1].tx.front(p.clock.cores));
    if (pins.input)
      v.incoming = *pins.input;
    v.tx_ready = Bits<1>(pins.output != nullptr);
    node_dut::Inputs in{};
    in.p = wire(v);
    auto [control, output, row, cvalid, ovalid, svalid] = tick(dut, in);
    require(known(cvalid).toBool(), "CU control stalled");
    auto c = known(control);
    Status s{};
    s.bsp = c.bsp_ready.value();
    s.pending = c.pending.value();
    p.events = c.events.value();
    p.armed = c.armed.value();
    s.dma = c.dma.value();
    s.wake = c.wake.toBool();
    s.issue = c.issue.value();
    s.accepted = c.accepted.toBool();
    if (s.accepted) {
      require(p.cmd && !p.submitted, "duplicate submit");
      p.submitted = true;
      ++p.commands;
    }
    require(known(ovalid).toBool(), "node output stalled");
    auto out = known(output);
    const auto &r = out.completion;
    if (r.op.value()) {
      require(v.take.toBool(), "response without credit");
      p.completion =
          Completion{r.result.value(), unsigned(r.tid.value()),
                     unsigned(r.tag.value()), unsigned(r.op.value())};
    }
    if (out.packet.length.value()) {
      require(pins.output, "TX overflow");
      *pins.output = out.packet;
      pins.sent = true;
    }
    if (!known(svalid).toBool()) {
      s.busy = true;
      return s;
    }
    auto m = known(row);
    s.grants = m.grants.value();
    if (s.grants & Grant::H)
      p.hv[0].tx.pop(p.clock.cores + 1);
    if (s.grants & Grant::V)
      p.hv[1].tx.pop(p.clock.cores + 1);
    pins.accepted = s.grants & Grant::Rx;
    if (m.reply_h.length.value())
      reply(p, m.reply_h);
    if (m.reply_v.length.value())
      reply(p, m.reply_v);
    s.bankReads = m.bank_reads.value();
    s.bankWrites = m.bank_writes.value();
    s.rxBytes = m.rx_bytes.value();
    s.dst = m.dst.value();
    s.incoming = m.incoming.toBool();
    s.txn = m.txn.value();
    s.sourceTxn = m.source_txn.value();
    s.arrivalTxn = m.arrival_txn.value();
    s.arrival = m.arrival.toBool();
    s.reading = m.dma.toBool();
    s.busy = m.busy.toBool() || c.busy.toBool() || s.grants || s.dma || s.issue;
    return s;
  }
};
} // namespace
std::unique_ptr<NodeModel> makeNode() { return std::make_unique<Compute>(); }
} // namespace dut
