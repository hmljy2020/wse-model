#pragma once
#include "model/adapters/ssm/core.hpp"
#include <atomic>
#include <barrier>
#include <thread>
#include <vector>

// One owner per core, including its command port and H/V queues. The main
// thread runs lane zero and is the only thread that advances the mesh.
class CorePool {
  std::deque<Node> &nodes;
  const unsigned jobs;
  std::barrier<> gate;
  bool stopping = false;
  std::atomic<bool> workFailed{false};
  std::vector<std::exception_ptr> errors;
  std::vector<std::jthread> workers;

  void sync() {
    if (jobs > 1)
      gate.arrive_and_wait();
  }

  bool execute(unsigned lane) noexcept {
    try {
      for (unsigned i = lane; i < nodes.size(); i += jobs) {
        auto &core = nodes[i].core;
        if (core.done())
          continue;
        core.work();
        if (core.last_event().type == CORE_EVENT::ERROR)
          throw std::runtime_error(core.last_error());
      }
    } catch (...) {
      errors[lane] = std::current_exception();
      workFailed = true;
    }

    // No core may enter Xfer unless all cores completed Work successfully.
    sync();
    if (workFailed)
      return false;

    bool active = false;
    try {
      for (unsigned i = lane; i < nodes.size(); i += jobs) {
        auto &n = nodes[i];
        if (n.core.done())
          continue;
        if (n.core.xfer() == CORE_EVENT::ERROR)
          throw std::runtime_error(n.core.last_error());
        if (n.core.done())
          require(!n.core.last_event().code, "core halted with failure");
        else
          active = true;
      }
    } catch (...) {
      errors[lane] = std::current_exception();
    }
    return active;
  }

  void worker(unsigned lane) {
    for (;;) {
      sync();
      if (stopping)
        return;
      if (!execute(lane)) {
        // Halted cores never restart. Their SRAM is still visible to the mesh.
        gate.arrive_and_drop();
        return;
      }
      sync();
    }
  }

public:
  CorePool(std::deque<Node> &nodes, unsigned jobs)
      : nodes(nodes), jobs(jobs), gate(jobs), errors(jobs) {
    workers.reserve(jobs - 1);
    try {
      for (unsigned lane = 1; lane < jobs; ++lane)
        workers.emplace_back([this, lane] { worker(lane); });
    } catch (...) {
      // Release started workers even if thread creation failed partway.
      stopping = true;
      (void)gate.arrive(jobs - workers.size());
      throw;
    }
  }

  ~CorePool() {
    stopping = true;
    sync();
  }

  void step() {
    sync(); // Publish the previous NoC step and this cycle's memory replies.
    execute(0);
    sync(); // All core state and external requests are now visible to the host.
    for (const auto &error : errors)
      if (error)
        std::rethrow_exception(error);
  }
};
