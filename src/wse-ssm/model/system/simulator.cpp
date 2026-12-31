#include "core_factory.h"
#include "interfaces/fabric.hpp"
#include "scheduler.hpp"
#include <charconv>
#include <chrono>
#include <fstream>
#include <iostream>
#include <string_view>
#include <sys/resource.h>

static void simulate(std::deque<Node> &nodes, Clock &clock, const Config &cfg,
                     std::ostream &trace) {
  std::vector<Port *> ports;
  for (auto &node : nodes)
    ports.push_back(&node.port);
  Fabric mesh(ports, trace);
  CorePool pool(nodes, std::min<unsigned>(cfg.jobs, nodes.size()));
  auto start = std::chrono::steady_clock::now();
  while (clock.cores < cfg.limit) {
    if (clock.coreEdge())
      pool.step();
    mesh.step();
    auto tick = clock.tick;
    clock.advance();
    if (!std::all_of(nodes.begin(), nodes.end(),
                     [](const Node &n) { return n.core.done(); }))
      continue;
    // Once SSM halts it cannot consume another response.
    for (auto &n : nodes)
      require(n.port.live.empty(), "upstream HALT with outstanding memory");
    if (!mesh.drained())
      continue;
    auto us = std::chrono::duration_cast<std::chrono::microseconds>(
                  std::chrono::steady_clock::now() - start)
                  .count();
    rusage usage{};
    getrusage(RUSAGE_SELF, &usage);
    std::cout << "host_us=" << us << " peak_rss_kib=" << usage.ru_maxrss
              << '\n';
    for (auto &n : nodes)
      n.report();
    std::cout << "ticks=" << tick << " tiles=" << mesh.received
              << " payload_bytes=" << mesh.delivered
              << " core_cycles=" << clock.cores << " noc_cycles=" << clock.noc
              << " core_hz=" << cfg.coreHz << " noc_hz=" << cfg.nocHz
              << " core_period=" << clock.corePeriod
              << " noc_period=" << clock.nocPeriod
              << " core_phase=" << clock.corePhase
              << " noc_phase=" << clock.nocPhase << " stages=" << cfg.stages
              << " depth=" << cfg.depth << " columns=" << mesh.columns()
              << " capacity=" << mesh.capacity() << " packets=" << mesh.traffic
              << " hops=" << mesh.hops << " link_cycles=" << mesh.wireCycles
              << " steps=";
    for (unsigned i = 0; i < nodes.size(); i++)
      std::cout << (i ? "," : "") << nodes[i].core.cycle();
    std::cout << '\n';
    return;
  }
  for (auto &n : nodes) {
    uint64_t pc = 0;
    n.core.get_pc(pc);
    std::cerr << "core=" << n.port.id << " pc=" << pc
              << " outstanding=" << n.port.live.size() << '\n';
  }
  mesh.diagnose(std::cerr);
  throw std::runtime_error("cycle limit before cores and network drained");
}

int main(int argc, char **argv) try {
  Config cfg;
  std::ofstream trace;
  unsigned count = 0;
  int i = 1;
  while (i < argc && std::string_view(argv[i]).starts_with("--")) {
    std::string_view opt = argv[i++];
    if (opt == "--mesh-first") {
      cfg.meshFirst = true;
      continue;
    }
    if (opt == "--four-pe") {
      cfg.fourPe = true;
      continue;
    }
    require(i < argc, "option missing argument");
    if (opt == "--trace") {
      trace.open(argv[i++]);
      require(bool(trace), "cannot open NoC trace");
      continue;
    }
    std::string_view val = argv[i++];
    auto parse = [&](auto &n, bool allowZero = false) {
      auto result = std::from_chars(val.data(), val.data() + val.size(), n);
      require(result.ec == std::errc() && result.ptr == val.end() &&
                  (allowZero || n),
              "invalid integer option");
    };
    if (opt == "--core-hz")
      parse(cfg.coreHz);
    else if (opt == "--noc-hz")
      parse(cfg.nocHz);
    else if (opt == "--core-phase")
      parse(cfg.corePhase, true);
    else if (opt == "--noc-phase")
      parse(cfg.nocPhase, true);
    else if (opt == "--jobs")
      parse(cfg.jobs);
    else if (opt == "--nodes")
      parse(count);
    else if (opt == "--limit")
      parse(cfg.limit);
    else if (opt == "--bridge-depth")
      parse(cfg.bridgeDepth);
    else if (opt == "--depth")
      parse(cfg.depth);
    else if (opt == "--stages")
      parse(cfg.stages);
    else if (opt == "--latency")
      parse(cfg.latency);
    else
      throw std::runtime_error("unknown option: " + std::string(opt));
  }
  unsigned n = argc - i;
  if (!count)
    count = n == 2 || n == 5 ? 2 : Fabric::capacity();
  require(count <= Fabric::capacity() && (n == count || n == count + 3),
          "usage: [--nodes N] [--four-pe] [--jobs J] ELF... [address length "
          "dump-prefix]");
  require(core_abi_version() == CORE_INTF_ABI_VERSION &&
              (core_capabilities() & CORE_CAP_PHASE_API) &&
              !(core_capabilities() & CORE_CAP_STUB),
          "SSM ABI mismatch");
  require(!setenv("GFSIM_CORE_BOOT", cfg.fourPe ? "fourpe" : "baremetal", 1),
          "cannot configure timing model");
  std::cout << "backend=gfsim_core latency=" << cfg.latency << '\n';
  Clock clock(cfg);
  std::deque<Node> nodes;
  for (unsigned j = 0; j < count; ++j)
    nodes.emplace_back(j, count, cfg, clock, argv[i++]);
  simulate(nodes, clock, cfg, trace.is_open() ? trace : std::cout);
  if (trace.is_open()) {
    trace.close();
    require(bool(trace), "NoC trace write failed");
  }
  if (n > count) {
    auto addr = std::stoull(argv[i], nullptr, 0),
         size = std::stoull(argv[i + 1], nullptr, 0);
    require(addr < SRAM && size <= SRAM - addr, "bad dump range");
    for (const auto &node : nodes) {
      std::ofstream stream(std::string(argv[i + 2]) +
                               std::to_string(node.port.id) + ".bin",
                           std::ios::binary);
      std::vector<char> bytes(size);
      node.port.read(bytes.data(), addr, size);
      stream.write(bytes.data(), size);
      stream.close();
      require(bool(stream), "dump failed");
    }
  }
  return 0;
} catch (const std::exception &e) {
  std::cerr << e.what() << '\n';
  return 1;
}
