import type { RunMode } from '../library/types';

type Values = Record<string, unknown>;
export interface ModelUse {
  field: string; use: string; set_in: string; value: string; default: string | null; default_from: string | null;
  overridden: boolean; in_force: boolean; server: string;
}
export interface ModeOfUse {
  mode: string; label: string; says: string; chat_model: string; run: string | null; key: string | null; down: string; up: string;
  down_in_force: string; up_in_force: string; network: string | null; network_key: string | null; embedding: string | null;
}
interface Failure { at: number; call: string; model: string; server: string; holder: string; collection: string | null; detail: string }
// holders: each holder's name and the time its hold was last renewed (state/model-pins.json, app/engines/model_pins.py)
interface Pin { model: string; server: string; prior: boolean; holders: Record<string, number>; restore_attempts?: number }
export interface SystemShown {
  models: ModelUse[]; server_models: string[]; tts_steps_range: [number, number];
  modes: { mode: string; rows: ModeOfUse[]; networks: [string, string][]; embeddings: [string, string][]; one_model: string | null; budget: { down: string; up: string } };
  settings: {
    tier1: Values; tier2_platform: Values; tier3: Values;
    tier2: { collection: string; label?: string; plugin: string; profile: string | null; embed_mode: string | null; acquire_enabled: boolean; license_ack: unknown; embed_recipe: string; reranker: string }[];
  };
  health: { names: string[]; url: string; ok: boolean }[]; refusals: { name: string; path: string; reason: string }[];
  boot_report: { collection: string; label: string; ok: boolean; message: string }[];
  model_pins: { pins: Pin[]; stuck: Pin[]; shown: { count: number; fresh: number; recent: Failure[] } | null };
  run_modes: RunMode[];
}
export interface NodeShown { system: SystemShown }
export interface NodeEvent { ts: number; level: string; collection?: string | null; stage: string; doc_uid?: string | null; message: string }

export interface Model { model: string; shown: string; backend: string; vram: number; uses: string[]; paged: number; parked: boolean; louise: boolean }
export interface Models { rows: Model[]; asked: string[]; failed: string[]; louise: number; other: number }
export interface Device {
  card: string; pdev: string; driver: string; vendor_id: string; device_id: string; vendor: string | null; name: string | null;
  vram_total: number | null; vram_used: number | null; used: number | null; free: number | null; used_pct: number; attributed: number; unattributed: number;
  processes: unknown[]; models: Models | null; bar: { louise: number; other: number; outside: number; outside_bytes: number } | null;
  paging: { cpu: string | null; paged: number; paged_pct: number; other: number; other_pct: number; available: number; total: number; scale: number; floor: number | null } | null;
  sensors: { fans: number[]; temps: [string, number][]; power_w: number | null; power_cap_w: number | null; clock_mhz: number | null; clock_max_mhz: number | null } | null;
}
export interface Governor {
  state: 'absent' | 'error' | 'running'; error?: string; pinned?: boolean; rest_mhz?: number; max_mhz?: number; hold_mhz?: number;
  level?: { name?: string; error?: string; via?: string; power_w?: number; max_freq_mhz?: number; fan?: string; pending?: string; clamped?: Record<string, string> } | null;
}
export interface Throughput {
  now: { tokens_known: boolean; tokens_per_s: number | null; tokens_per_text: number | null; busy: number | null; tokens: number; texts: number; untold: number; models: Record<string, number> };
  embedding: number; now_minutes: number; levels_hours: number; left: [number, string][];
  levels: { collections: number; minutes: number; tokens_per_s: number; tokens_per_text: number | null; busy: number | null; p10: number | null; median: number | null; p90: number | null; names: Record<string, number> }[];
}
export interface Gpu {
  state: string; url?: string; error?: string; notes?: string[]; devices: Device[]; models: Models | null; cpu: Model[]; unplaced: Model[];
  governor: Governor | null; throughput: Throughput | null; busy_now: Record<string, [number, number]> | null; busy_now_s: number;
}
