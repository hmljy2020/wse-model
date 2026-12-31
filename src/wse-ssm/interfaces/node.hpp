#pragma once
#include <cstddef>
#include <cstdint>
#include <memory>

struct Port;
namespace wse::router {
struct Tile;
}

namespace dut {
using Packet = wse::router::Tile;

// Pin encodings from wse.ni and wse.sram. The DUT owns the grants.
enum PacketKind : unsigned { Push, Read, Write, Data, WriteAck, DmaAck };
enum Grant : unsigned { Idle = 0, H = 1, V = 2, Rx = 4, Dma = 8 };

// Inputs are frozen before either clock runs. Outputs are handshake events
// for this edge only, never combinational paths into the other clock.
struct Pins {
  const Packet *input = nullptr;
  Packet *output = nullptr;
  bool accepted = false, sent = false;
};
struct Status {
  unsigned bsp = 0, grants = 0, rxBytes = 0, dst = 0, txn = 0;
  unsigned bankReads = 0, bankWrites = 0;
  unsigned sourceTxn = 0, arrivalTxn = 0;
  unsigned pending = 0, dma = 0, issue = 0;
  bool accepted = false, incoming = false, arrival = false;
  bool reading = false, wake = false, busy = false;
};
struct NodeModel {
  virtual ~NodeModel() = default;
  virtual void read(void *bytes, uint32_t addr, size_t n) const = 0;
  virtual void write(const void *bytes, uint32_t addr, size_t n) = 0;
  virtual Status step(Port &port, Pins &pins, unsigned start) = 0;
};
struct MeshModel {
  virtual ~MeshModel() = default;
  virtual void step(Pins *pins, unsigned active) = 0;
};
struct BspModel {
  virtual ~BspModel() = default;
  virtual unsigned step(const unsigned *ready, unsigned active) = 0;
};
std::unique_ptr<NodeModel> makeNode();
std::unique_ptr<BspModel> makeBsp();
std::unique_ptr<MeshModel> makeMesh();
} // namespace dut
