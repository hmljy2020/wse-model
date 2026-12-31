// Standalone gfsim_core direct boot. No WSE host, fabric or device service.
#include "loopback_soc.h"
#include "superscalarNpuSim/superscalar_npu_core.h"

#include <fstream>
#include <iostream>
#include <iterator>
#include <stdexcept>
#include <string_view>
#include <vector>

int main(int argc, char **argv) try {
  const bool wide = argc == 5 && std::string_view(argv[4]) == "--fp8";
  if (argc != 4 && !wide)
    throw std::runtime_error(
        "usage: wse-native-matmul code.bin inputs.bin result.bin [--fp8]");

  core_segment_t segments[2];
  segments[0].addr = 0x1000;
  segments[1].addr = 0x20400;
  std::vector<char> bytes[2];
  for (int i = 0; i < 2; ++i) {
    std::ifstream input(argv[1 + i], std::ios::binary);
    bytes[i].assign(std::istreambuf_iterator<char>(input),
                    std::istreambuf_iterator<char>());
    if (bytes[i].empty() || input.bad())
      throw std::runtime_error("cannot read boot segment");
    segments[i].data = bytes[i].data();
    segments[i].size = bytes[i].size();
  }
  core_image_t image;
  image.segments = segments;
  image.count = 2;
  image.entry_pc = segments[0].addr;

  LoopbackSoc soc;
  SuperScalarNpuCore core(0, &soc, core_config_t{}, {"core.soc_enable=true"});
  if (!core.load_image(image))
    throw std::runtime_error(core.last_error());
  while (core.can_step() && core.cycle() < 10000) {
    if (core.step() == CORE_EVENT::ERROR)
      throw std::runtime_error(core.last_error());
    soc.step_one_cycle();
  }
  const auto threads = core.thread_retirement();
  if (threads.size() != 1 || !threads.front().retired_insts)
    throw std::runtime_error("expected one active PE");
  if (!core.done() || core.last_event().type != CORE_EVENT::HALT ||
      core.last_event().code)
    throw std::runtime_error("missing successful ACRC1 exit");
  if (!soc.sent_reqs() || soc.outstanding() ||
      soc.sent_reqs() != soc.recv_resps())
    throw std::runtime_error("loopback memory did not drain");

  std::vector<char> result(16 * (wide ? 128 : 16) * 4);
  if (!soc.pv_read(result.data(), 0x21000, result.size()))
    throw std::runtime_error("cannot read product");
  std::ofstream file(argv[3], std::ios::binary);
  file.write(result.data(), result.size());
  file.close();
  if (!file)
    throw std::runtime_error("cannot save product");
  std::cout << "gfsim_core + LoopbackSoc, one PE, HALT 0, cycles="
            << core.cycle() << " retired=" << threads.front().retired_insts
            << " replies=" << soc.recv_resps() << '\n';
  return 0;
} catch (const std::exception &e) {
  std::cerr << e.what() << '\n';
  return 1;
}
