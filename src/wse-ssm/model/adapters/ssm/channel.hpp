#pragma once
#include "external_channel.hpp"
#include "interfaces/port.hpp"

// WSE ABI translation only. The external port is defined by the SSM patch.
class CommandChannel : public ExternalChannel {
protected:
  Port &p;

public:
  explicit CommandChannel(Port &port) : p(port) {}
  bool enabled() const override { return true; }

  bool offer(const ExternalRequest &r) override {
    require(r.tid < p.externalStart.size() && r.tag <= UINT8_MAX,
            "invalid external tag");
    if (p.cmd) {
      require(p.cmd->tid == r.tid && p.cmd->tag == r.tag,
              "external request changed during stall");
      if (!p.submitted)
        return false;
      p.cmd.reset();
      p.submitted = false;
      return true;
    }
    p.cmd = decode(r);
    p.externalStart[r.tid] = p.clock.tick;
    return false;
  }

private:
  Command decode(const ExternalRequest &r) const {
    const auto *a = r.args;
    Command c{};
    c.op = r.op;
    c.tid = r.tid;
    c.tag = r.tag;
    require(r.reply == (r.op != Subscribe), "external response mode");
    switch (r.op) {
    case Send:
      // D0, D1: byte address with optional 32-bit row stride in high half.
      // D2: peer[7:0], counter[9:8]. D3: width, rows minus one.
      c.src = uint32_t(a[0]);
      c.dst = uint32_t(a[1]);
      c.srcStride = a[0] >> 32;
      c.dstStride = a[1] >> 32;
      c.peer = a[2] & 255;
      c.counter = (a[2] >> 8) & 3;
      c.length = uint32_t(a[3]);
      c.rows = (a[3] >> 32) + 1;
      require(
          a[2] < 1024 && c.peer < p.peers && c.length && c.rows &&
              uint64_t(c.rows) * c.length <= (128u << 10) &&
              uint64_t(c.src) + c.length + uint64_t(c.rows - 1) * c.srcStride <=
                  SRAM &&
              uint64_t(c.dst) + c.length + uint64_t(c.rows - 1) * c.dstStride <=
                  SRAM,
          "invalid native push");
      break;
    case Subscribe:
      require(a[0] < 4 && a[1] <= UINT32_MAX && a[2] < 4, "invalid subscribe");
      c.counter = a[0];
      c.target = a[1];
      c.spr = a[2];
      break;
    case Wait:
      require(a[0] < 4, "invalid wait");
      c.spr = a[0];
      break;
    case WaitAny:
      require(a[0] && a[0] < 16, "invalid wait mask");
      c.mask = a[0];
      break;
    case Bsp:
      require(a[0] < 8, "invalid BSP");
      c.slot = a[0];
      break;
    default:
      throw std::logic_error("unrecognized external operation");
    }
    return c;
  }

public:
  bool receive(ExternalResult &r) override {
    if (!p.completion)
      return false;
    const auto &c = *p.completion;
    r = {c.tid, c.tag, c.result};
    const auto elapsed = p.clock.tick - p.externalStart[c.tid];
    if (c.op == Wait || c.op == WaitAny)
      p.waitTicks += elapsed;
    if (c.op == Bsp)
      p.bspTicks += elapsed;
    p.consumed = c;
    p.completion.reset();
    return true;
  }
};
