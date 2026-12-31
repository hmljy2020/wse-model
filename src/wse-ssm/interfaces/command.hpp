#pragma once
#include <cstdint>

// Shared by the SSM ABI decoder and the Node binding. See wse.isa.
enum Operation : unsigned {
  Subscribe = 6,
  Wait = 7,
  WaitAny = 8,
  Send = 9,
  Bsp = 12
};
struct Command {
  unsigned op;
  unsigned src = 0, dst = 0, peer = 0, length = 0;
  unsigned counter = 0, target = 0, spr = 0, mask = 0, slot = 0;
  unsigned rows = 1, srcStride = 0, dstStride = 0;
  unsigned tid = 0, tag = 0;
};
struct Completion {
  uint64_t result;
  unsigned tid = 0, tag = 0, op = 0;
};
