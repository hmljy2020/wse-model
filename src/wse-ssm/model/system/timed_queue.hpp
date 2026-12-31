#pragma once
#include <algorithm>
#include <cstddef>
#include <cstdint>
#include <deque>

// A value and its slot credit can become visible on different edges.
// Both are timestamped in the receiving side's local edge count.
template <class T> class TimedQueue {
  struct Entry {
    uint64_t due;
    T data;
  };
  std::deque<Entry> values;
  std::deque<uint64_t> credits;

public:
  std::size_t high = 0;
  bool space(uint64_t edge, unsigned depth) {
    while (!credits.empty() && credits.front() <= edge)
      credits.pop_front();
    return values.size() + credits.size() < depth;
  }
  void push(uint64_t due, const T &t) {
    values.push_back({due, t});
    high = std::max(high, values.size());
  }
  const T *front(uint64_t edge) const {
    if (values.empty() || values.front().due > edge)
      return nullptr;
    return &values.front().data;
  }
  void pop(uint64_t credit) {
    values.pop_front();
    credits.push_back(credit);
  }
  std::size_t occupied() const { return values.size() + credits.size(); }
};
