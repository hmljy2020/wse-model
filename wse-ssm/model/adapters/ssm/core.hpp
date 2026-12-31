#pragma once
#include "soc_endpoint.hpp"
#include "superscalarNpuSim/superscalar_npu_core.h"

struct Node {
  Port port;
  SocEndpoint bus;
  SuperScalarNpuCore core;
  Node(unsigned id, unsigned count, const Config &cfg, const Clock &clock,
       const char *path);
  void report() const;
};
