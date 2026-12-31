#pragma once
#include "interfaces/node.hpp"
#include "pycircuit_system.hpp"
#include <string>
namespace dut {
using gfsim::Bits;
template <class T> auto wire(const T &v) { return gfsim::wire<T>::known(v); }
inline auto bit(bool v) { return wire(Bits<1>(v)); }
template <class T> T known(const gfsim::wire<T> &v) {
  if (!v.isFullyKnown())
    throw std::runtime_error("undefined DUT result");
  return v.value();
}
template <class D>
auto tick(D &dut, typename D::Inputs &in, bool reset = false) {
  if (reset) {
    dut.system().Build();
    dut.system().Reset();
  }
  in.pyc_7079635f727374 = bit(reset);
  for (bool high : {false, true}) {
    in.pyc_7079635f636c6b = bit(high);
    dut.drive(in);
    if (dut.system().Step() != gfsim::SimStepResult::Running) {
      auto err = dut.system().failureInfo();
      throw std::runtime_error(std::string(err.instance) + " " +
                               std::string(err.code) + " " +
                               std::string(err.message));
    }
  }
  return dut.sample();
}
} // namespace dut
