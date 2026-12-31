#pragma once
#include "command.hpp"
#include "memory.hpp"
#include "model/system/clock.hpp"
#include "node.hpp"
#include <optional>
#include <unordered_map>

// State shared by one gfsim endpoint and its pyCircuit binding.
struct Port {
  unsigned id, peers;
  const Config &cfg;
  const Clock &clock;
  std::unique_ptr<dut::NodeModel> model = dut::makeNode();

  std::optional<Command> cmd;
  bool submitted = false;
  bool responseReady = true;
  std::optional<Completion> completion, consumed;
  std::array<uint64_t, 4> externalStart{};
  std::array<Lane, 2> hv;
  std::unordered_map<unsigned, Transaction> live;

  unsigned events = 0, armed = 0;
  uint64_t commandStalls = 0, txBlocked = 0, rxBlocked = 0;
  uint64_t arrivals = 0, commands = 0, descriptors = 0;
  uint64_t reads = 0, writes = 0, replies = 0, readBytes = 0, writeBytes = 0,
           stalls = 0;
  uint64_t waitTicks = 0, bspTicks = 0, rows = 0, latencyTicks = 0;

  Port(unsigned i, unsigned n, const Config &c, const Clock &t)
      : id(i), peers(n), cfg(c), clock(t) {}

  void read(void *b, uint32_t addr, size_t n) const { model->read(b, addr, n); }
  void write(const void *b, uint32_t addr, size_t n) {
    model->write(b, addr, n);
  }
  bool drained() const { return live.empty() && !cmd && !completion; }
};
