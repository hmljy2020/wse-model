#include "interfaces/fabric.hpp"
#include "model/system/network_bridge.hpp"
#include "pycircuit_system.hpp"
#include <cstring>
#include <iostream>
#include <sstream>

using namespace dut;
using gfsim::Bits;

namespace {
void cdc(bool reverse) {
  Config cfg;
  Clock clk(cfg);
  AsyncFIFO<unsigned> fifo;
  unsigned sent = 0, received = 0;
  while (received < 50) {
    unsigned *wr = nullptr;
    const unsigned *rd = nullptr;
    auto core = [&] {
      if (clk.coreEdge())
        wr = fifo.write(clk.cores, 1);
    };
    auto noc = [&] {
      if (clk.nocEdge())
        rd = fifo.read(clk.noc);
    };
    if (reverse) {
      noc();
      core();
    } else {
      core();
      noc();
    }
    if (rd) {
      require(*rd == received, "CDC ordering");
      if (!received)
        require(clk.tick == 66, "write visibility");
      ++received;
    }
    if (wr) {
      if (sent == 1)
        require(clk.tick == 120, "slot reused early");
      *wr = sent++;
    }
    fifo.commit(rd, wr, clk.after(clk.corePeriod, clk.corePhase, 2),
                clk.after(clk.nocPeriod, clk.nocPhase, 2));
    clk.advance();
    require(clk.tick < 10000, "CDC did not advance");
  }
}

struct Pair {
  Config cfg;
  Clock clk;
  Port a, b;
  std::ostringstream log;
  Fabric mesh;
  Pair() : clk(cfg), a(0, 2, cfg, clk), b(1, 2, cfg, clk), mesh({&a, &b}, log) {
    cfg.bridgeDepth = 1;
  }
  void step() {
    mesh.step();
    clk.advance();
    require(clk.cores < 20000, "protocol timeout");
  }
  void issue(Port &p, Command c) {
    require(!p.cmd && !p.submitted, "busy command port");
    p.cmd = c;
    while (!p.submitted)
      step();
    p.cmd.reset();
    p.submitted = false;
  }
  Completion take(Port &p) {
    while (!p.completion)
      step();
    auto rsp = *p.completion;
    p.completion.reset();
    return rsp;
  }
};

void transfers() {
  Pair test;
  auto &a = test.a;
  auto &b = test.b;
  constexpr unsigned width = 2051, stride = 3101, rows = 5;
  std::vector<uint8_t> data(stride * rows), result(data.size(), 0x55),
      expected = result;
  for (unsigned i = 0; i < data.size(); ++i)
    data[i] = uint8_t(i * 89 + 17);
  for (unsigned i = 0; i < rows; ++i)
    std::copy_n(data.data() + i * stride, width, expected.data() + i * stride);
  a.write(data.data(), 1021, data.size());
  b.write(result.data(), 2037, result.size());
  // A wait on thread 0 must not prevent thread 1's subscription or wake.
  test.issue(b, {.op = Subscribe, .counter = 1, .target = 1, .spr = 2});
  test.issue(b, {.op = Wait, .spr = 2, .tag = 7});
  test.issue(b, {.op = Subscribe, .counter = 2, .spr = 1});
  b.responseReady = false;
  test.issue(b, {.op = WaitAny, .mask = 6, .tid = 1, .tag = 8});
  for (int i = 0; i < 100; ++i)
    test.step();
  require(!b.completion, "response lost backpressure");
  b.responseReady = true;
  auto early = test.take(b);
  require(early.result == 1 && early.tag == 8 && early.tid == 1,
          "wrong arbitration");
  Command d{.op = Send,
            .src = 1021,
            .dst = 2037,
            .peer = 1,
            .length = width,
            .counter = 1,
            .rows = rows,
            .srcStride = stride,
            .dstStride = stride};
  test.issue(a, d);
  require(test.take(a).result == 0 && b.arrivals == 0,
          "DMA submit must precede remote completion");
  auto late = test.take(b);
  require(late.result == 2 && late.tag == 7 && b.arrivals == 1, "lost wake");
  b.read(result.data(), 2037, result.size());
  require(result == expected, "strided payload or guard mismatch");
  while (!test.mesh.drained())
    test.step();
  require(test.mesh.sent == 15 && test.mesh.received == 15 &&
              test.mesh.delivered == width * rows,
          "DMA accounting");
  // Late subscription observes the existing cumulative count.
  test.issue(b, {.op = Subscribe, .counter = 1, .target = 1});
  test.issue(b, {.op = Wait});
  require(test.take(b).result == 0, "late subscription");
  // Saturate SQ, hold the source stable, verify failure has no side effects.
  d.length = 16384;
  d.rows = 1;
  for (unsigned i = 1; i <= 9; ++i) {
    d.tag = i;
    test.issue(a, d);
    auto r = test.take(a);
    require(r.tag == i && r.result == (i <= 8 ? uint64_t(i) : UINT64_MAX),
            "SQ overflow");
  }
  while (!test.mesh.drained())
    test.step();
  require(b.arrivals == 9 && test.mesh.sent == 15 + 8 * 16,
          "phantom transaction");
  for (unsigned i = 0; i < 260; ++i) {
    d.length = 1;
    test.issue(a, d);
    require(test.take(a).result == 9 + i, "DMA slot reuse");
    while (!test.mesh.drained())
      test.step();
  }
  require(b.arrivals == 269, "counter wrap or duplicate notification");
}

void registerOnArrival() {
  Config cfg;
  Clock clk(cfg);
  Port p(0, 2, cfg, clk);
  Packet fragment{}, ack{};
  fragment.length = Bits<11>(1);
  fragment.source = Bits<32>(1);
  fragment.enables = Bits<256>(1);
  auto step = [&](const Packet *input = nullptr) {
    Pins pins{input, &ack};
    auto status = p.model->step(p, pins, 0);
    if (input)
      require(pins.accepted, "incoming fragment stalled");
    if (status.accepted) {
      p.cmd.reset();
      p.submitted = false;
    }
    return status;
  };
  step(&fragment);
  require(step().incoming, "missing SRAM write");
  require(!step().arrival, "Push signaled before the finish stage");
  Command sub{.op = Subscribe, .target = 1, .spr = 1};
  p.cmd = sub;
  auto simultaneous = step();
  require(simultaneous.arrival && simultaneous.accepted,
          "missed simultaneous POST");
  // Hold a second subscription to this same counter during registration.
  sub.spr = 2;
  p.cmd = sub;
  auto blocked = step();
  require(!blocked.accepted && blocked.issue == Subscribe && p.cmd &&
              p.cmd->spr == 2,
          "POST did not hold under backpressure");
  require(step().accepted, "POST not accepted on retry");
  for (unsigned winner : {1, 2}) {
    p.cmd = Command{.op = WaitAny, .mask = 6, .tag = winner};
    require(step().accepted, "wait not admitted");
    for (int i = 0; !p.completion && i < 12; ++i)
      step();
    require(p.completion && p.completion->tag == winner &&
                p.completion->result == winner,
            "WaitAny priority or duplicate consumption");
    p.completion.reset();
  }
  step();
  require(!p.events && !p.armed && p.commands == 4,
          "leaked event or duplicate command");
}

// A full TX bridge must not delay the TransID reply. Conversely, an
// unavailable reply port must not block a DMA that was already admitted.
void independentOutputs() {
  Config cfg;
  Clock clk(cfg);
  Port p(0, 2, cfg, clk);
  Packet packet{};
  auto step = [&](bool txReady) {
    Pins pins{nullptr, txReady ? &packet : nullptr};
    if (p.model->step(p, pins, 0).accepted) {
      p.cmd.reset();
      p.submitted = false;
    }
    clk.advance();
    return pins.sent;
  };
  p.cmd = Command{
      .op = Send, .dst = 2048, .peer = 1, .length = 1025, .tid = 1, .tag = 17};
  for (unsigned i = 0; i < 20; ++i)
    require(!step(false), "TX ignored backpressure");
  require(p.completion && p.completion->result == 0 &&
              p.completion->tag == 17 && p.completion->tid == 1 &&
              p.completion->op == Send,
          "missing admission reply");
  require(step(true) && packet.length.value() == 1024, "first fragment lost");
  require(step(true) && packet.length.value() == 1 &&
              packet.dst.value() == 3072,
          "last fragment lost");
  p.completion.reset();
  require(!step(true) && !p.completion, "duplicate completion");
}

// The last 8 KiB of SRAM must stream into eight 1 KiB packets. Measure
// only bank reads, independent of command setup and output latency.
void readBandwidth() {
  Config cfg;
  cfg.coreHz = cfg.nocHz;
  Clock clk(cfg);
  Port p(0, 2, cfg, clk);
  constexpr unsigned bytes = 8192;
  std::array<uint64_t, bytes / 8> data{};
  for (unsigned i = 0; i < data.size(); ++i)
    data[i] = 0xfdbc854776ae5b61ULL * (i + 1);
  p.write(data.data(), SRAM - bytes, bytes);
  p.cmd = Command{.op = Send, .src = SRAM - bytes, .peer = 1, .length = bytes};
  unsigned reads = 0, packets = 0;
  for (unsigned i = 0; i < 40; ++i) {
    Packet out{};
    Pins pins{nullptr, &out};
    auto s = p.model->step(p, pins, 0);
    if (s.accepted)
      p.cmd.reset();
    require(!s.bankWrites, "unexpected write during read test");
    if (s.bankReads || (reads && reads < bytes / 512)) {
      require(s.bankReads == 0xf, "gap in four-bank read stream");
      ++reads;
    }
    if (pins.sent) {
      require(packets < 8 && out.kind.value() == Push &&
                  out.length.value() == 1024 && out.offset.value() == packets,
              "wrong DMA fragment at full read bandwidth");
      for (unsigned j = 0; j < 128; ++j)
        require(out.data.word(j) == data[128 * packets + j],
                "DMA stripe assembly corrupted data");
      ++packets;
    }
    clk.advance();
  }
  require(reads == 16 && packets == 8, "expected 512 B/cycle for 16 cycles");
  std::cout << "PASS SRAM read 8192 B in 16 consecutive access cycles\n";
}

// Four different rows, one request per bank. All four return paths are
// active together. Check each payload, including zeroes past its end.
void parallelBanks() {
  Config cfg;
  cfg.coreHz = cfg.nocHz;
  Clock clk(cfg);
  Port p(0, 2, cfg, clk);
  constexpr unsigned stride = 512 + 128;
  std::array<std::array<uint64_t, 16>, 4> data{};
  for (unsigned bank = 0; bank < 4; ++bank) {
    for (unsigned j = 0; j < 16; ++j)
      data[bank][j] = bank * 100 + j + 1;
    p.write(data[bank].data(), stride * bank, 128);
  }
  p.cmd = Command{.op = Send, .src = 3 * stride, .peer = 1, .length = 128};
  for (unsigned cycle = 0;; ++cycle) {
    require(cycle < 10, "DMA not issued");
    Pins pins{};
    auto s = p.model->step(p, pins, 0);
    if (s.accepted)
      p.cmd.reset();
    clk.advance();
    if (s.issue == Send)
      break;
  }
  for (unsigned i = 0; i < 2; ++i) {
    Transaction t{stride * i, 0, i + 1, i, 128, 0, stride * i, true};
    p.live.emplace(t.txn, t);
    p.hv[i].tx.push(clk.cores, t);
  }
  Packet read{};
  read.kind = Bits<3>(Read);
  read.source = Bits<32>(1);
  read.dst = Bits<27>(2 * stride);
  read.length = Bits<11>(128);
  unsigned sent = 0;
  for (unsigned i = 0; i < 10; ++i) {
    Packet out{};
    Pins pins{i == 0 ? &read : nullptr, &out};
    auto s = p.model->step(p, pins, 0);
    require(s.grants == (i == 0 ? (H | V | Rx | Dma) : 0u),
            "disjoint requests did not issue together");
    require(s.bankReads == (i == 1 ? 15u : 0u) && !s.bankWrites,
            "unexpected bank access");
    if (pins.sent) {
      unsigned bank = out.kind.value() == Push ? 3 : 2;
      require((bank == 3 || out.kind.value() == PacketKind::Data) &&
                  !(sent & (1u << bank)) && out.length.value() == 128,
              "invalid network reply");
      for (unsigned j = 0; j < 128; ++j)
        require(out.data.word(j) == (j < 16 ? data[bank][j] : 0),
                "read leaked data from another bank");
      sent |= 1u << bank;
    }
    clk.advance();
    if (i == 3) {
      for (unsigned lane = 0; lane < 2; ++lane) {
        auto *reply = p.hv[lane].rx.front(clk.cores);
        require(reply &&
                    !std::memcmp(reply->data.data(), data[lane].data(), 128),
                "incorrect parallel H/V read");
      }
    }
  }
  require(sent == 12, "missing RX or DMA output");
}

void blockedInjection() {
  Config cfg;
  Clock clk(cfg);
  Port p(0, 2, cfg, clk);
  // Withhold all injection credits. Fill TX, then keep a fifth remote
  // request valid and check that both local V and RX can still commit.
  for (unsigned i = 1; i <= 5; ++i)
    p.hv[0].tx.push(0,
                    Transaction{GlobalBase + Window, 0, i, 0, 1, 1, 0, true});
  for (int i = 0; i < 12; ++i) {
    Pins pins{};
    p.model->step(p, pins, 0);
    clk.advance();
  }
  auto *head = p.hv[0].tx.front(clk.cores);
  require(head && head->txn == 5, "TX failed to hold the fifth request");
  Transaction local{128, 0, 6, 1, 1, 0, 128, false};
  local.enables[0] = 1;
  local.data[0] = 71;
  p.live.emplace(6, local);
  p.hv[1].tx.push(0, local);
  Packet incoming{};
  incoming.length = Bits<11>(1);
  incoming.source = Bits<32>(1);
  incoming.enables = Bits<256>(1);
  incoming.data = Bits<8192>(37);
  bool accepted = false;
  unsigned arrivals = 0;
  for (int i = 0; i < 40; ++i) {
    if (i == 18) {
      local.txn = 7;
      local.data[0] = 99;
      p.live.emplace(7, local);
      p.hv[1].tx.push(clk.cores, local);
    }
    Pins pins{accepted ? nullptr : &incoming, nullptr};
    auto s = p.model->step(p, pins, 0);
    accepted |= pins.accepted;
    arrivals += s.arrival;
    clk.advance();
  }
  uint8_t data[129] = {};
  p.read(data, 0, sizeof data);
  require(accepted && arrivals == 1 && data[0] == 37 && data[128] == 99 &&
              p.hv[1].rx.front(clk.cores),
          "TX pressure blocked incoming push or local SRAM");
  Packet output{};
  unsigned replies = 0, reads = 0;
  for (int i = 0; i < 20; ++i) {
    Pins pins{nullptr, &output};
    p.model->step(p, pins, 0);
    if (pins.sent) {
      replies += output.kind.value() == 5;
      reads += output.kind.value() == 1;
    }
    clk.advance();
  }
  require(replies == 1 && reads == 5, "TX lost or duplicated a packet");
}

// A remote read response must make progress even if local reads would
// otherwise occupy the H/V return port every cycle.
void sharedReturnPort() {
  Config cfg;
  cfg.depth = 32;
  Clock clk(cfg);
  Port p(0, 2, cfg, clk);
  for (unsigned i = 1; i <= cfg.depth; ++i) {
    Transaction read{0, 0, i, 0, 1, 0, 0, true};
    p.live.emplace(i, read);
    p.hv[0].tx.push(0, read);
  }
  p.live.emplace(33, Transaction{GlobalBase + Window, 0, 33, 1, 1, 1, 0, true});
  Packet reply{};
  reply.kind = Bits<3>(PacketKind::Data);
  reply.txn = Bits<32>(33);
  reply.length = Bits<11>(1);
  reply.data = Bits<8192>(71);
  bool accepted = false;
  for (unsigned i = 0; i < 48; ++i) {
    Pins pins{i >= 6 && !accepted ? &reply : nullptr, nullptr};
    p.model->step(p, pins, 0);
    accepted |= pins.accepted;
    clk.advance();
    if (i == 16)
      require(accepted, "local reads starved the remote response");
  }
  auto *remote = p.hv[1].rx.front(clk.cores);
  require(remote && remote->data[0] == 71 && p.hv[0].rx.occupied() == cfg.depth,
          "shared return port lost a response");
}

// Stop network injection while accepting one Push per edge. The reply
// FIFO has eight slots, including ACKs that are still in the SRAM pipeline.
void replyCredits() {
  Config cfg;
  Clock clk(cfg);
  Port p(0, 2, cfg, clk);
  Packet t{}, out{};
  t.source = Bits<32>(1);
  t.length = Bits<11>(1);
  t.enables = Bits<256>(1);
  unsigned sent = 0, arrived = 0, acked = 0;
  constexpr unsigned count = 48;
  for (unsigned cycle = 0; cycle < 100; ++cycle) {
    t.dst = Bits<27>(sent);
    t.data = Bits<8192>(sent + 1);
    t.txn = Bits<32>(sent);
    Pins pins{sent < count ? &t : nullptr, cycle < 20 ? nullptr : &out};
    auto s = p.model->step(p, pins, 0);
    if (cycle < 20)
      require(pins.accepted == (cycle < 8), "wrong reserved ACK capacity");
    sent += pins.accepted;
    if (s.incoming)
      require(s.txn == s.dst && s.rxBytes == 1, "wrong write identity");
    if (s.arrival) {
      uint8_t value = 0;
      p.read(&value, arrived, 1);
      require(s.arrivalTxn == arrived && value == arrived + 1,
              "arrival before matching write");
      ++arrived;
    }
    if (pins.sent) {
      require(out.kind.value() == DmaAck && out.txn.value() == acked &&
                  acked < arrived,
              "wrong ACK after backpressure");
      ++acked;
    }
    clk.advance();
  }
  require(sent == count && arrived == count && acked == count,
          "reply credits leaked");
}

void outOfOrder() {
  Config cfg;
  Clock clk(cfg);
  Port p(0, 2, cfg, clk);
  Packet ack{};
  for (unsigned k : {1, 0}) {
    Packet t{};
    t.length = Bits<11>(3);
    t.dst = Bits<27>(k * 3);
    t.offset = Bits<11>(k);
    t.kind = Bits<3>(0);
    t.source = Bits<32>(1);
    t.data = Bits<8192>(k + 41);
    t.enables = Bits<256>(k);
    bool consumed = false;
    unsigned arrivals = 0;
    for (unsigned i = 0; i < 10; ++i) {
      Pins pins{consumed ? nullptr : &t, &ack};
      auto s = p.model->step(p, pins, 0);
      consumed |= pins.accepted;
      arrivals += s.arrival;
    }
    require(consumed && arrivals == 1 - k, "last fragment signaled early");
  }
  require(ack.kind.value() == 5, "DMA ack missing");
}
} // namespace
int main() try {
  cdc(false);
  cdc(true);
  readBandwidth();
  parallelBanks();
  outOfOrder();
  registerOnArrival();
  blockedInjection();
  sharedReturnPort();
  replyCredits();
  independentOutputs();
  transfers();
  std::cout << "PASS host CDC, out-of-order RX, strided DMA, SQ pressure, wake "
               "and reuse\n";
} catch (const std::exception &e) {
  std::cerr << e.what() << '\n';
  return 1;
}
