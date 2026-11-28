"use client";

import { Activity, Network, Siren } from "lucide-react";
import { useSearchParams } from "next/navigation";
import { useCallback, useEffect, useState } from "react";

import { api } from "@/lib/api";
import type {
  AppConfig,
  Fleet,
  IncidentDetail as Detail,
  IncidentSummary,
  Scenario,
} from "@/lib/types";
import { useTickDriver } from "@/lib/useTickDriver";

import { FaultInjector } from "./FaultInjector";
import { FleetTopology } from "./FleetTopology";
import { IncidentDetail } from "./IncidentDetail";
import { IncidentList } from "./IncidentList";

function Panel({
  title,
  icon: Icon,
  children,
  className = "",
}: {
  title: string;
  icon: typeof Activity;
  children: React.ReactNode;
  className?: string;
}) {
  return (
    <section className={`rounded-lg border border-zinc-800 bg-zinc-950/80 p-3 backdrop-blur ${className}`}>
      <h2 className="mb-2.5 flex items-center gap-1.5 font-mono text-[10px] uppercase tracking-[0.2em] text-zinc-500">
        <Icon className="h-3.5 w-3.5 text-helix" />
        {title}
      </h2>
      {children}
    </section>
  );
}

export function Dashboard() {
  const [scenarios, setScenarios] = useState<Scenario[]>([]);
  const [fleet, setFleet] = useState<Fleet | null>(null);
  const [incidents, setIncidents] = useState<IncidentSummary[]>([]);
  const params = useSearchParams();
  const [selectedId, setSelected] = useState<string | null>(() => params.get("incident"));
  const setSelectedId = useCallback((id: string) => {
    setSelected(id);
    window.history.replaceState(null, "", `?incident=${id}`); // shareable deep link
  }, []);
  const [detail, setDetail] = useState<Detail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [config, setConfig] = useState<AppConfig | null>(null);
  const [tick, setTick] = useState(0);
  const refresh = useCallback(() => setTick((t) => t + 1), []);

  useEffect(() => {
    api.config().then(setConfig).catch(() => undefined);
    api.scenarios().then(setScenarios).catch(() => undefined);
    // Incident changes arrive over SSE; a slow poll covers dropped connections.
    const events = new EventSource(api.eventsUrl(), { withCredentials: true });
    events.addEventListener("incident", refresh);
    events.addEventListener("resync", refresh);
    const timer = setInterval(refresh, 15_000);
    return () => {
      events.close();
      clearInterval(timer);
    };
  }, [refresh]);

  useEffect(() => {
    let cancelled = false;
    Promise.all([api.fleet(), api.incidents()])
      .then(([f, list]) => {
        if (cancelled) return;
        setFleet(f);
        setIncidents(list);
        setError(null);
      })
      .catch((e: unknown) => {
        if (!cancelled) setError(`API unreachable: ${e instanceof Error ? e.message : "error"}`);
      });
    return () => {
      cancelled = true;
    };
  }, [tick]);

  useEffect(() => {
    if (!selectedId) return;
    let cancelled = false;
    api
      .incident(selectedId)
      .then((d) => !cancelled && setDetail(d))
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [selectedId, tick]);

  const shown = detail && detail.id === selectedId ? detail : null;
  const busy = incidents.some(
    (i) =>
      i.status === "investigating" ||
      i.latest_run_status === "queued" ||
      i.latest_run_status === "running",
  );
  useTickDriver(config?.mode === "serverless" && busy, refresh);

  async function inject(scenarioId: string) {
    try {
      const created = await api.injectFault(scenarioId);
      setNotice(null);
      setSelectedId(created.id);
      refresh();
    } catch (e) {
      setNotice(e instanceof Error ? e.message : "could not inject the fault");
    }
  }

  const unhealthy = fleet?.services.filter((s) => s.status !== "healthy").length ?? 0;

  return (
    <div className="grid-bg min-h-screen">
      <header className="border-b border-zinc-900 bg-black/70 px-4 py-3 backdrop-blur">
        <div className="mx-auto flex max-w-[1500px] flex-wrap items-center gap-3">
          <div className="flex items-center gap-2">
            <span className="h-2.5 w-2.5 rounded-full bg-helix shadow-[0_0_12px_#00f2ea]" />
            <h1 className="font-display text-2xl font-bold tracking-[0.15em] text-zinc-50">HELIX</h1>
          </div>
          <p className="text-xs text-zinc-500">autonomous on-call agent · investigates alerts, proposes fixes, asks before risky changes</p>
          <div className="ml-auto flex gap-3 font-mono text-[11px] text-zinc-400">
            <span>{fleet?.services.length ?? "–"} services</span>
            <span className={unhealthy ? "text-rose-300" : "text-emerald-300"}>{unhealthy} unhealthy</span>
            <span>{fleet?.open_incidents ?? 0} open incidents</span>
          </div>
        </div>
      </header>

      {config?.public && (
        <p className="mx-auto mt-3 max-w-[1500px] px-4 font-mono text-[11px] text-zinc-500">
          Public demo · incidents you create are private to this browser · {config.provider} agent
          {config.limits ? ` · up to ${config.limits.incidents_per_hour} incidents/hour` : ""}
        </p>
      )}
      {notice && (
        <p className="mx-auto mt-3 max-w-[1500px] px-4 text-xs text-amber-300" role="status">
          {notice}
        </p>
      )}
      {error && (
        <p className="mx-auto mt-3 max-w-[1500px] px-4 text-xs text-rose-300">
          {error}. Start the backend (see README) or set NEXT_PUBLIC_API_URL.
        </p>
      )}

      <main className="mx-auto grid max-w-[1500px] gap-3 p-4 lg:grid-cols-[minmax(280px,340px)_minmax(240px,300px)_1fr]">
        <div className="space-y-3">
          <Panel title="Fleet topology" icon={Network}>
            {fleet ? <FleetTopology services={fleet.services} /> : <div className="h-48" />}
          </Panel>
          <Panel title="Inject a fault" icon={Siren}>
            <FaultInjector scenarios={scenarios} onInject={inject} />
          </Panel>
        </div>
        <Panel title="Incidents" icon={Activity} className="lg:max-h-[calc(100vh-110px)] lg:overflow-y-auto">
          <IncidentList incidents={incidents} selectedId={selectedId} onSelect={setSelectedId} />
        </Panel>
        <Panel title="Investigation" icon={Activity} className="min-h-[420px]">
          {shown ? (
            <IncidentDetail
              key={shown.id}
              incident={shown}
              onDecide={async (actionId, approve) => {
                await api.decide(actionId, approve);
                refresh();
              }}
              onReinvestigate={async () => {
                await api.reinvestigate(shown.id);
                refresh();
              }}
            />
          ) : (
            <p className="py-16 text-center text-sm text-zinc-500">
              Select an incident, or inject a fault to watch the agent work it live.
            </p>
          )}
        </Panel>
      </main>
    </div>
  );
}
