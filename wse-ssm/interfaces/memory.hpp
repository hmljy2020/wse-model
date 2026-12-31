#pragma once
#include "model/system/timed_queue.hpp"
#include <array>
#include <cstdint>

constexpr uint32_t SRAM = 100u << 20;
constexpr uint64_t GlobalBase = 1ull << 32, Window = 1ull << 27;
struct Transaction {
  uint64_t address;
  unsigned src, txn, port, size, peer, dst;
  bool read;
  uint64_t issued = 0;
  std::array<uint64_t, 4> enables{};
  std::array<uint8_t, 256> data{};
};

struct Lane {
  TimedQueue<Transaction> tx, rx;
  uint64_t lastSend = UINT64_MAX;
  unsigned reserved = 0;
};
