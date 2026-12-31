#include "interfaces/fabric.hpp"
#include "model/adapters/ssm/soc_endpoint.hpp"

#include <algorithm>
#include <array>
#include <iostream>

namespace {
using Data = std::array<uint8_t, 256>;
using Memory = std::array<uint8_t, 1280>;
constexpr unsigned local = 64, remote = 1024 - 37;

struct Transfer {
  unsigned src, peer, lane, offset;
  enum Mask { Full, Partial, Zero } mask;
  uint64_t address() const {
    return src == peer ? offset : GlobalBase + Window * peer + offset;
  }
  soc_send_msg_t request(unsigned id, bool read) const {
    soc_send_msg_t m;
    m.type = read ? SOC_BUS_OP::RREQ : SOC_BUS_OP::WDAT;
    m.is_read = read;
    m.addr = address();
    m.size = Data{}.size();
    m.src_id = src;
    m.txn_id = id;
    m.port_id = lane;
    return m;
  }
};

// Both cores use the same IDs. H stays local, V crosses a row on its peer.
constexpr Transfer transfers[] = {
    {0, 0, 0, local, Transfer::Full},
    {0, 1, 1, remote, Transfer::Partial},
    {1, 1, 0, local, Transfer::Zero},
    {1, 0, 1, remote, Transfer::Partial},
};

// The first 32 reads must sustain II=1. Follow them with read/write
// hazards, including a split transaction that must hold the access stage.
void pipeline() {
  Config cfg;
  cfg.coreHz = cfg.nocHz;
  Clock clk(cfg);
  Port port(0, 1, cfg, clk);
  SocEndpoint bus(port);
  constexpr unsigned count = 40, width = 128;
  std::array<uint8_t, 4096> bytes{};
  for (unsigned i = 0; i < bytes.size(); ++i)
    bytes[i] = uint8_t(i / width * 17 + i);
  port.write(bytes.data(), 0, bytes.size());
  std::array<Data, count> expected{};
  std::array<unsigned, count> due{};
  unsigned next = 0;
  auto step = [&](unsigned grant) {
    dut::Pins pins{};
    auto status = port.model->step(port, pins, 0);
    require(status.grants == grant, "wrong grant or split bubble");
    clk.advance();
    unsigned ready = 0;
    for (auto &l : port.hv)
      ready += l.rx.front(clk.cores) != nullptr;
    bool valid = next < count && due[next] == clk.cores;
    require(ready == unsigned(valid), "unexpected H/V completion cycle");
    if (valid) {
      auto &m = port.live.at(next + 1);
      soc_recv_msg_t response{};
      Data data{};
      response.is_read = m.read;
      response.type = m.read ? SOC_BUS_OP::RDAT : SOC_BUS_OP::WRSP;
      response.port_id = m.port;
      response.data = data.data();
      response.size = width;
      bool read = m.read;
      require(bus.recv_channel(&response) == next + 1, "H/V reply reordered");
      if (read)
        require(data == expected[next], "pipeline read data mismatch");
      ++next;
    }
  };
  for (unsigned i = 0; i < count; ++i) {
    auto addr = i < 32 ? i * width : i < 36 ? 0u : 1000u;
    bool read = i < 32 || i % 2 == 0;
    auto lane = bus.get_port_id(addr);
    auto req = Transfer{0, 0, lane, addr, Transfer::Full}.request(i + 1, read);
    req.size = width;
    auto &data = expected[i];
    if (read) {
      std::copy_n(bytes.data() + addr, width, data.data());
    } else {
      data.fill(uint8_t(i));
      req.data = data.data();
      req.byte_mask[0] = req.byte_mask[1] = ~uint64_t{0};
      std::copy_n(data.data(), width, bytes.data() + addr);
    }
    unsigned beats = addr == 1000 ? 2 : 1;
    due[i] = clk.cores + beats + 3; // Finish at +3, H/V visible on next edge.
    for (unsigned j = 0; j < beats; ++j) {
      if (!j)
        bus.send_channel(req);
      step(j ? 0 : lane + 1);
    }
  }
  while (next < count)
    step(0);
  require(port.drained(), "H/V pipeline did not drain");
  decltype(bytes) actual;
  port.read(actual.data(), 0, actual.size());
  require(actual == bytes, "back-to-back write corrupted SRAM");
}

// H reads banks 0+1, V writes bank 1. The colliding requests must
// alternate, while a write to bank 3 can accompany the second H read.
void bankConflict() {
  Config cfg;
  cfg.coreHz = cfg.nocHz;
  Clock clk(cfg);
  Port port(0, 1, cfg, clk);
  SocEndpoint bus(port);
  Data data{};
  data.fill(0x59);
  auto send = [&](unsigned addr, unsigned id, bool read) {
    auto req =
        Transfer{0, 0, bus.get_port_id(addr), addr, Transfer::Full}.request(
            id, read);
    if (!read) {
      req.size = 128;
      req.data = data.data();
      req.byte_mask[0] = req.byte_mask[1] = ~uint64_t{0};
    }
    bus.send_channel(req);
  };
  auto step = [&](unsigned grants, unsigned reads, unsigned writes) {
    dut::Pins pins{};
    auto s = port.model->step(port, pins, 0);
    require(s.grants == grants && s.bankReads == reads &&
                s.bankWrites == writes,
            "bank conflict or wrong per-bank access");
    clk.advance();
  };
  send(0, 1, true);
  send(128, 2, false);
  step(dut::H, 0, 0);
  send(0, 3, true);
  step(dut::V, 3, 0);
  send(384, 4, false);
  step(dut::H | dut::V, 0, 2);
  step(0, 3, 8);
  step(0, 0, 0);
  step(0, 0, 0);
  Data expected{};
  for (unsigned id = 1; id <= 4; ++id) {
    soc_recv_msg_t response{};
    response.port_id = (id - 1) % 2;
    response.is_read = response.port_id == 0;
    response.type = response.is_read ? SOC_BUS_OP::RDAT : SOC_BUS_OP::WRSP;
    Data result{};
    response.size = result.size();
    response.data = result.data();
    require(bus.recv_channel(&response) == id, "bank conflict lost a response");
    if (id == 3)
      std::fill(expected.begin() + 128, expected.end(), 0x59);
    if (response.is_read)
      require(result == expected, "read observed wrong write order");
  }
  require(port.drained(), "bank conflict leaked a credit");
}

void test(uint64_t coreHz) {
  Config cfg;
  cfg.coreHz = coreHz;
  cfg.nocHz = 2'000'000'000;
  cfg.depth = 1;
  cfg.stages = 2;
  if (cfg.coreHz != cfg.nocHz)
    cfg.nocPhase = 17;
  Clock clock(cfg);
  Port a(0, 2, cfg, clock), b(1, 2, cfg, clock);
  SocEndpoint bus[] = {SocEndpoint(a), SocEndpoint(b)};
  Fabric fabric({&a, &b}, std::cout);

  // Like the simulator, do core work before NoC work at coincident edges.
  auto nextCore = [&] {
    do {
      fabric.step();
      clock.advance();
      require(clock.cores < 512, "H/V timeout");
    } while (!clock.coreEdge());
  };

  Memory expected[2];
  for (unsigned node : {0u, 1u}) {
    auto &bytes = expected[node];
    for (unsigned i = 0; i < bytes.size(); ++i)
      bytes[i] = uint8_t(13 * i + 71 * node);
    require(bus[node].pv_write(bytes.data(), 0, bytes.size()),
            "SRAM setup failed");
  }

  for (bool read : {false, true}) {
    for (auto t : transfers) {
      auto &source = bus[t.src];
      auto m = t.request(1 + t.lane + 2 * read, read);
      require(source.get_port_id(m.addr) == t.lane, "wrong H/V route");
      Data data{};
      if (!read) {
        m.data = data.data();
        for (unsigned word = 0; word < 4; ++word) {
          if (t.mask == Transfer::Zero)
            m.byte_mask[word] = 0;
          if (t.mask == Transfer::Partial)
            m.byte_mask[word] = 0x1111111111111111ULL << word;
        }
        // The enabled residue changes at every 64-byte mask word.
        for (unsigned i = 0; i < data.size(); ++i) {
          auto &byte = expected[t.peer][t.offset + i];
          data[i] = byte ^ 0xff;
          if (t.mask == Transfer::Full ||
              (t.mask == Transfer::Partial && i % 4 == i / 64))
            byte = data[i];
        }
      }
      require(source.can_send_req(m), "missing initial H/V credit");
      source.send_channel(m);
    }

    // Withhold receive space until every reply has been pending for
    // several edges. One outstanding request fills each lane.
    unsigned held = 0;
    while (held < 4) {
      nextCore();
      require(!fabric.drained(), "drained with outstanding replies");
      if (clock.cores == 1) {
        uint8_t byte = 0;
        require(bus[0].pv_read(&byte, local, 1) && byte == uint8_t(13 * local),
                "request crossed on its issuing edge");
      }
      bool ready = true;
      for (auto t : transfers) {
        auto &source = bus[t.src];
        soc_recv_msg_t reply;
        reply.type = read ? SOC_BUS_OP::RDAT : SOC_BUS_OP::WRSP;
        reply.is_read = read;
        reply.port_id = t.lane;
        if (!source.has_pop_req(reply)) {
          require(!held, "response lost under backpressure");
          ready = false;
          continue;
        }
        require(!source.can_send_req(t.request(5 + t.lane, true)),
                "credit returned before receive");
        if (!read) {
          Data actual{};
          require(bus[t.peer].pv_read(actual.data(), t.offset, actual.size()) &&
                      std::equal(actual.begin(), actual.end(),
                                 expected[t.peer].begin() + t.offset),
                  "WRSP before masked write is visible");
        }
      }
      if (!ready)
        continue;
      if (!held) {
        for (unsigned node : {0u, 1u}) {
          Memory bytes{};
          require(bus[node].pv_read(bytes.data(), 0, bytes.size()) &&
                      bytes == expected[node],
                  "unexpected SRAM write");
          // RDAT already queued must survive a subsequent SRAM update.
          if (read) {
            bytes.fill(0);
            require(bus[node].pv_write(bytes.data(), 0, bytes.size()),
                    "SRAM update failed");
          }
        }
      }
      ++held;
    }

    for (auto t : transfers) {
      auto &source = bus[t.src];
      Data data{};
      soc_recv_msg_t reply;
      reply.type = read ? SOC_BUS_OP::RDAT : SOC_BUS_OP::WRSP;
      reply.is_read = read;
      reply.port_id = t.lane;
      reply.data = data.data();
      reply.size = data.size();
      require(source.has_pop_req(reply), "missing H/V response");
      auto id = source.recv_channel(&reply);
      require(id == 1 + t.lane + 2 * read && reply.txn_id == id &&
                  reply.src_id == t.src && reply.addr == t.address() &&
                  reply.is_read == read && reply.size == data.size(),
              "incorrect response metadata");
      if (read)
        require(std::equal(data.begin(), data.end(),
                           expected[t.peer].begin() + t.offset),
                "incorrect read after WRSP");
    }
    require(fabric.drained(), "unconsumed H/V transaction");
  }
  require(fabric.traffic == 8,
          "expected four remote requests and four replies");
  // A core blocked on an event may still need an instruction fetch or
  // memory response to make progress. Do not notify until the read retires.
  auto issue = [&](unsigned node, ExternalRequest r) {
    while (!bus[node].offer(r))
      nextCore();
  };
  issue(0, {Subscribe, 0, 0, false, {1, 1, 2}});
  for (auto op : {Wait, Bsp}) {
    issue(0, {op, 0, 1, true, {op == Wait ? 2u : 0u}});
    for (int delay = 0; delay < 5; ++delay)
      nextCore();
    auto read = transfers[op == Wait ? 0 : 1].request(7, true);
    while (!bus[0].can_send_req(read))
      nextCore();
    bus[0].send_channel(read);
    soc_recv_msg_t reply;
    Data bytes{};
    reply.type = SOC_BUS_OP::RDAT;
    reply.port_id = read.port_id;
    reply.data = bytes.data();
    reply.size = bytes.size();
    while (!bus[0].has_pop_req(reply))
      nextCore();
    require(bus[0].recv_channel(&reply) == 7 && !a.completion, "early release");
    if (op == Wait)
      issue(1, {Send, 0, 2, true, {0, 0, 1u << 8, 4}});
    else
      issue(1, {Bsp, 0, 2, true, {0}});
    for (unsigned i : {0u, 1u}) {
      ExternalResult result{};
      while (!bus[i].receive(result))
        nextCore();
      require(result.tag == i + 1 &&
                  result.value == (i == 0 && op == Wait ? 2u : 0u),
              "unexpected external reply");
    }
    while (!fabric.drained())
      nextCore();
  }
  std::cout << "PASS H/V memory, core=" << coreHz << " NoC=" << cfg.nocHz
            << '\n';
}
} // namespace

int main() try {
  pipeline();
  bankConflict();
  test(2'000'000'000);
  test(1'650'000'000);
  return 0;
} catch (const std::exception &e) {
  std::cerr << e.what() << '\n';
  return 1;
}
