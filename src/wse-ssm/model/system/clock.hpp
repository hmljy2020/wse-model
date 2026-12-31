#pragma once
#include <algorithm>
#include <cstdint>
#include <numeric>
#include <stdexcept>

inline void require(bool ok, const char *message) {
  if (!ok)
    throw std::runtime_error(message);
}

struct Config {
  uint64_t coreHz = 1650000000, nocHz = 2000000000;
  uint64_t corePhase = 0, nocPhase = 0;
  unsigned stages = 2, depth = 8, bridgeDepth = 4, latency = 1, jobs = 1;
  uint64_t limit = 100000;
  bool meshFirst = false;
  bool fourPe = false;
};

// The integer time base is lcm(coreHz,nocHz). Phase is measured in ticks.
// Count only destination edges strictly after publication, including when
// both clocks rise together.
struct Clock {
  uint64_t corePeriod, nocPeriod, corePhase, nocPhase;
  uint64_t tick, cores = 0, noc = 0;
  explicit Clock(const Config &c)
      : corePhase(c.corePhase), nocPhase(c.nocPhase),
        tick(std::min(corePhase, nocPhase)) {
    require(c.coreHz && c.nocHz && c.limit && c.depth && c.bridgeDepth &&
                c.latency && c.stages,
            "invalid clock or queue configuration");
    const auto d = std::gcd(c.coreHz, c.nocHz);
    corePeriod = c.nocHz / d;
    nocPeriod = c.coreHz / d;
    require(corePhase < corePeriod && nocPhase < nocPeriod,
            "phase must be smaller than the period");
    require(c.limit < UINT64_MAX / corePeriod &&
                c.limit * corePeriod + corePhase <=
                    UINT64_MAX -
                        std::max<uint64_t>(nocPeriod, 2ull * UINT32_MAX),
            "simulation time overflows");
  }
  uint64_t after(uint64_t period, uint64_t phase, unsigned stages) const {
    return tick < phase ? stages - 1 : (tick - phase) / period + stages;
  }
  bool coreEdge() const { return tick == corePhase + cores * corePeriod; }
  bool nocEdge() const { return tick == nocPhase + noc * nocPeriod; }
  void advance() {
    if (coreEdge())
      ++cores;
    if (nocEdge())
      ++noc;
    tick = std::min(corePhase + cores * corePeriod, nocPhase + noc * nocPeriod);
  }
};
