#pragma once
#include "interfaces/port.hpp"
#include "pycircuit_support.hpp"
namespace dut {
// Separate evaluation from publication. No same-tick read-through or reuse.
template <class T> class AsyncFIFO {
  TimedQueue<T> fifo;
  T offered{};
  const T *head = nullptr;
  bool space = false;

public:
  const T *read(uint64_t edge) { return head = fifo.front(edge); }
  T *write(uint64_t edge, unsigned depth) {
    space = fifo.space(edge, depth);
    return space ? &offered : nullptr;
  }
  void commit(bool pop, bool push, uint64_t creditDue, uint64_t dataDue) {
    require((!pop || head) && (!push || space), "invalid FIFO handshake");
    if (pop)
      fifo.pop(creditDue);
    if (push)
      fifo.push(dataDue, offered);
    head = nullptr;
    space = false;
  }
  size_t occupied() const { return fifo.occupied(); }
  bool empty() const { return occupied() == 0; }
};
struct NetworkBridge {
  AsyncFIFO<Packet> tx, rx;
  void evaluate(Port &p, Pins &core, Pins &noc) {
    auto &clk = p.clock;
    core = {};
    noc = {};
    if (clk.coreEdge()) {
      core.input = rx.read(clk.cores);
      core.output = tx.write(clk.cores, p.cfg.bridgeDepth);
    }
    if (clk.nocEdge()) {
      noc.input = tx.read(clk.noc);
      noc.output = rx.write(clk.noc, p.cfg.bridgeDepth);
    }
  }
  void commit(const Port &p, const Pins &core, const Pins &noc) {
    const auto &clk = p.clock;
    auto toCore = clk.after(clk.corePeriod, clk.corePhase, p.cfg.stages);
    auto toNoc = clk.after(clk.nocPeriod, clk.nocPhase, p.cfg.stages);
    tx.commit(noc.accepted, core.sent, toCore, toNoc);
    rx.commit(core.accepted, noc.sent, toNoc, toCore);
  }
};
} // namespace dut
