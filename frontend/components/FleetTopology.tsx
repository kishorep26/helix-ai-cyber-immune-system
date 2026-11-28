import clsx from "clsx";

import type { ServiceState } from "@/lib/types";

// Fixed layered layout: edge -> APIs -> internal services -> data stores / vendors.
const POSITIONS: Record<string, [number, number]> = {
  "web-gateway": [300, 40],
  "checkout-api": [190, 120],
  "search-svc": [430, 120],
  "payments-svc": [110, 205],
  "inventory-svc": [290, 205],
  "stripe-api": [60, 290],
  "orders-db": [210, 290],
  "redis-cache": [370, 290],
};

const FILL = {
  healthy: "#10b981",
  degraded: "#f59e0b",
  critical: "#f43f5e",
} as const;

export function FleetTopology({ services }: { services: ServiceState[] }) {
  const known = services.filter((s) => POSITIONS[s.name]);
  return (
    <svg viewBox="0 0 520 330" className="h-auto w-full" role="img" aria-label="Service topology">
      {known.flatMap((s) =>
        s.depends_on
          .filter((d) => POSITIONS[d])
          .map((dep) => {
            const [x1, y1] = POSITIONS[s.name];
            const [x2, y2] = POSITIONS[dep];
            const hot = s.status !== "healthy" && known.find((k) => k.name === dep)?.status !== "healthy";
            return (
              <line
                key={`${s.name}-${dep}`}
                x1={x1}
                y1={y1}
                x2={x2}
                y2={y2}
                stroke={hot ? "#f43f5e" : "#3f3f46"}
                strokeWidth={hot ? 1.6 : 1}
                strokeDasharray={hot ? "4 3" : undefined}
              />
            );
          }),
      )}
      {known.map((s) => {
        const [x, y] = POSITIONS[s.name];
        const color = FILL[s.status];
        return (
          <g key={s.name} data-testid={`node-${s.name}`} data-status={s.status}>
            <title>{`${s.name} (${s.kind}) — ${s.status}${s.breaches.length ? `: ${s.breaches.join(", ")}` : ""}`}</title>
            {s.status !== "healthy" && (
              <circle cx={x} cy={y} r={20} fill={color} opacity={0.18} className="animate-ping-slow" />
            )}
            <circle
              cx={x}
              cy={y}
              r={11}
              fill="#09090b"
              stroke={color}
              strokeWidth={2.5}
              strokeDasharray={s.kind === "external" ? "3 2" : undefined}
            />
            <circle cx={x} cy={y} r={4} fill={color} />
            <text
              x={x}
              y={y + 26}
              textAnchor="middle"
              className={clsx("font-mono text-[10px]", s.status === "healthy" ? "fill-zinc-400" : "fill-zinc-100")}
            >
              {s.name}
              {s.replicas > 1 ? ` ×${s.replicas}` : ""}
            </text>
          </g>
        );
      })}
    </svg>
  );
}
