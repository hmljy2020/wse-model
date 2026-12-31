#include "drive.hpp"
#include "ports.hpp"
namespace dut {
class Tree final : public BspModel {
  barrier_dut dut;

public:
  Tree() {
    barrier_dut::Inputs in{};
    for (auto p : pins(in))
      *p = wire(wse::bsp::BspRequest{});
    tick(dut, in, true);
  }
  unsigned step(const unsigned *ready, unsigned active) override {
    barrier_dut::Inputs in{};
    auto ins = pins(in);
    for (unsigned i = 0; i < Capacity; ++i)
      *ins[i] = wire(wse::bsp::BspRequest{Bits<8>(i < active ? 255 : 0),
                                          Bits<8>(i < active ? ready[i] : 0)});
    return known(tick(dut, in).result).value();
  }
};
std::unique_ptr<BspModel> makeBsp() { return std::make_unique<Tree>(); }
} // namespace dut
