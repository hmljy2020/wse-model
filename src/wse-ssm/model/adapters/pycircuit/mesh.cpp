#include "drive.hpp"
#include "interfaces/fabric.hpp"
#include "ports.hpp"
unsigned Fabric::capacity() { return Capacity; }
unsigned Fabric::columns() { return Columns; }
namespace dut {
class Network final : public MeshModel {
  mesh_dut dut;

public:
  Network() {
    mesh_dut::Inputs in{};
    for (auto p : pins(in))
      *p = wire(wse::network::Port{});
    tick(dut, in, true);
  }
  void step(Pins *ports, unsigned n) override {
    mesh_dut::Inputs in{};
    auto ins = pins(in);
    for (unsigned i = 0; i < Capacity; ++i) {
      wse::network::Port v{};
      if (i < n) {
        if (ports[i].input) {
          v.valid = Bits<1>(1);
          v.packet = *ports[i].input;
        }
        v.ready = Bits<1>(ports[i].output != nullptr);
      }
      *ins[i] = wire(v);
    }
    auto out = tick(dut, in);
    auto results = pins(out);
    for (unsigned i = 0; i < n; ++i) {
      auto r = known(*results[i]);
      ports[i].accepted = r.accepted.toBool();
      ports[i].sent = r.ejected.toBool();
      if (ports[i].sent)
        *ports[i].output = r.packet;
    }
  }
};
std::unique_ptr<MeshModel> makeMesh() { return std::make_unique<Network>(); }
} // namespace dut
