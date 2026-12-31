#include "interfaces/fabric.hpp"
#include "model/system/network_bridge.hpp"
#include "pycircuit_system.hpp"
#include <bit>
#include <ostream>

using namespace dut;

struct Fabric::Model {
  std::vector<Port *> ports;
  std::vector<NetworkBridge> bridges;
  std::vector<Pins> core, noc;
  std::vector<Status> status;
  std::vector<unsigned> ready;
  std::unique_ptr<MeshModel> mesh = makeMesh();
  std::unique_ptr<BspModel> bsp = makeBsp();
  unsigned start = 0;
  uint64_t injected = 0, ejected = 0;
  explicit Model(const std::vector<Port *> &ps)
      : ports(ps), bridges(ps.size()), core(ps.size()), noc(ps.size()),
        status(ps.size()), ready(ps.size()) {}
};
Fabric::Fabric(const std::vector<Port *> &ports, std::ostream &out)
    : model(new Model(ports)), trace(out) {
  require(!ports.empty() && ports.size() <= capacity(),
          "mesh capacity exceeded");
}
Fabric::~Fabric() = default;
bool Fabric::drained() const {
  auto &m = *model;
  if (sent != received || m.injected != m.ejected)
    return false;
  for (size_t i = 0; i < m.ports.size(); ++i) {
    auto &b = m.bridges[i];
    if (!m.ports[i]->drained() || !b.tx.empty() || !b.rx.empty() ||
        m.status[i].busy || m.status[i].pending)
      return false;
  }
  return true;
}
void Fabric::diagnose(std::ostream &out) const {
  auto &m = *model;
  out << "tick=" << m.ports.front()->clock.tick << " injected=" << m.injected
      << " ejected=" << m.ejected << '\n';
  for (size_t i = 0; i < m.ports.size(); ++i) {
    auto &b = m.bridges[i];
    auto &s = m.status[i];
    auto &p = *m.ports[i];
    out << "node=" << i << " tx_slots=" << b.tx.occupied()
        << " rx_slots=" << b.rx.occupied() << " event_mask=" << p.events
        << " reserved_mask=" << p.armed << " pending_threads=" << s.pending
        << " dma_slots=" << s.dma << " bsp=" << s.bsp << " busy=" << s.busy
        << " cmd=" << (p.cmd ? p.cmd->op : 0) << " submitted=" << p.submitted
        << " rsp=" << bool(p.completion) << '\n';
  }
}

// Observe only handshake events and registered outputs. Tracing and
// utilization estimates do not feed back into the clock schedule.
void Fabric::observeCore(unsigned i, bool hadCompletion) {
  auto &p = *model->ports[i];
  const auto &pins = model->core[i];
  const auto &s = model->status[i];
  auto log = [&]() -> std::ostream & {
    return trace << p.clock.tick << " node=" << i;
  };
  if (p.consumed) {
    auto r = *p.consumed;
    log() << " resume=" << r.op << " tid=" << r.tid << " tag=" << r.tag << '\n';
    p.consumed.reset();
  }
  if (p.cmd && !p.submitted) {
    ++p.commandStalls;
    log() << " blocked=" << p.cmd->op << " tid=" << p.cmd->tid
          << " tag=" << p.cmd->tag << '\n';
  }
  if (!pins.output)
    ++p.txBlocked;
  if (pins.input && !pins.accepted)
    ++p.rxBlocked;
  if (s.accepted)
    log() << " accept=" << p.cmd->op << " tid=" << p.cmd->tid
          << " tag=" << p.cmd->tag << '\n';
  if (s.issue)
    log() << " issue=" << s.issue << '\n';
  if (s.wake)
    log() << " wake=1\n";
  if (s.reading)
    log() << " source=" << s.sourceTxn << '\n';
  p.rows += std::popcount(s.bankReads | s.bankWrites);
  if (s.incoming) {
    delivered += s.rxBytes;
    log() << " write=" << s.dst << " bytes=" << s.rxBytes << " txn=" << s.txn
          << '\n';
  }
  if (s.arrival) {
    ++p.arrivals;
    log() << " arrival=" << s.arrivalTxn << '\n';
  }
  if (pins.accepted && pins.input->kind.value() == PacketKind::Push) {
    ++received;
    log() << " rx=" << pins.input->txn.value()
          << " from=" << pins.input->source.value() << '\n';
  }
  if (pins.accepted && pins.input->kind.value() == PacketKind::DmaAck) {
    // Exactly one acknowledgement per successfully admitted descriptor.
    ++p.descriptors;
    log() << " ack=" << pins.input->txn.value() << '\n';
  }
  if (pins.sent && pins.output->kind.value() == PacketKind::Push) {
    ++sent;
    log() << " tx=" << pins.output->txn.value()
          << " bytes=" << pins.output->length.value() << '\n';
  }
  if (!hadCompletion && p.completion)
    log() << " complete=" << p.completion->op
          << " result=" << p.completion->result << " tid=" << p.completion->tid
          << " tag=" << p.completion->tag << '\n';
}

void Fabric::observeMesh(unsigned i) {
  auto &m = *model;
  const auto &n = m.noc[i];
  const auto &clock = m.ports[i]->clock;
  if (n.accepted) {
    auto &t = *n.input;
    auto distance = std::abs(int(i % columns()) - int(t.x.value())) +
                    std::abs(int(i / columns()) - int(t.y.value()));
    unsigned beats = t.kind.value() == PacketKind::Read ||
                             t.kind.value() >= PacketKind::WriteAck
                         ? 1
                         : (t.length.value() + 63) / 64;
    hops += distance;
    wireCycles += distance * beats;
    ++traffic;
    ++m.injected;
    if (t.kind.value() == PacketKind::Push)
      trace << clock.tick << " node=" << i << " inject=" << t.txn.value()
            << " peer=" << t.y.value() * columns() + t.x.value() << "\n";
  }
  if (n.sent) {
    ++m.ejected;
    auto &t = *n.output;
    require(i == t.y.value() * columns() + t.x.value(),
            "router destination mismatch");
    if (t.kind.value() == PacketKind::Push)
      trace << clock.tick << " node=" << i << " eject=" << t.txn.value()
            << " from=" << t.source.value() << "\n";
  }
}

void Fabric::step() {
  auto &m = *model;
  auto &clock = m.ports.front()->clock;
  const unsigned count = m.ports.size();
  for (unsigned i = 0; i < count; ++i)
    m.bridges[i].evaluate(*m.ports[i], m.core[i], m.noc[i]);
  const bool meshFirst = m.ports.front()->cfg.meshFirst;
  if (clock.nocEdge() && meshFirst)
    m.mesh->step(m.noc.data(), count);
  if (clock.coreEdge()) {
    auto start = m.bsp->step(m.ready.data(), count);
    for (unsigned i = 0; i < count; ++i) {
      auto &p = *m.ports[i];
      auto &pins = m.core[i];
      auto &s = m.status[i];
      bool had = p.completion.has_value();
      s = p.model->step(p, pins, m.start);
      m.ready[i] = s.bsp;
      observeCore(i, had);
    }
    m.start = start;
  }
  if (clock.nocEdge() && !meshFirst)
    m.mesh->step(m.noc.data(), count);
  for (unsigned i = 0; i < count; ++i) {
    auto &n = m.noc[i];
    observeMesh(i);
    m.bridges[i].commit(*m.ports[i], m.core[i], n);
  }
}
