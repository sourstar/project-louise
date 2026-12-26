/** What the Library's routes answer, as far as its pages read it (07 §7.4). */
export interface License { class: string | null; state: string; needs_ack: boolean; ok: boolean; credits?: string[] }
export interface CopyState { state: string; reasons: string[]; enforced: boolean; vector_leg: boolean; vector_leg_reason?: string }
type Stage = 'fetch' | 'rdf' | 'fts' | 'embed';
type PerStage<T> = Partial<Record<Stage, T | null>>;
export interface Gate { collection: string; role: string; run_short: string; model: string; since_text: string; end_text: string | null; alone?: boolean }
export interface Fetched {
  complete: boolean; label?: string; containers?: boolean; done: number; total: number; remote_total?: number | null;
  no_snapshot?: boolean; counting?: boolean; source?: string; docs_total?: number | null; docs_done?: number | null;
  records?: number | null; has_extras?: boolean; extra_done?: number; extra_total?: number;
}
export interface Figures {
  done: number | null; target: number | null; faulted: number; counted_at?: unknown; side?: boolean; held?: number | null;
  why?: string | null; main_only?: boolean; behind?: number; behind_line?: string;
}
export interface EmbedSlices {
  noun: string; nouns: string; all: boolean; smart: boolean; line: string; declined: number | null; one_archive: boolean; total: number;
  embedded: string[]; rows: { name: string; short: string; label: string; embedded: boolean; part: boolean; documents?: number | null }[];
}
/** The top of a card: all a reader is shown. */
export interface CardTop {
  name: string; label: string; plugin_label: string; profile: string; space_id: string;
  embedder: { name: string; quant?: string | null; served: string } | null;
  license: License; copy_state: CopyState | null; frozen: { says: string; when?: string } | null;
  hidden: boolean; paused: { by?: string; when?: string } | null; embed_blocked: string[];
  fetched: Fetched | null; figures: Figures | null; genesis: { standalone?: boolean; imported_vectors: number; producer: string; declares_coverage?: boolean } | null;
  counts_pending: boolean; counts_age: number; counts_every?: number; embed_mode: 'off' | 'lazy' | 'all' | 'p2p';
  rdf_done: number; fts_done: number; embed_done: number;
  stage_targets: PerStage<number>; stage_superseded?: PerStage<number>; stage_etas: PerStage<string>; stage_eta_why: PerStage<string>;
  embed_eta: { best?: string | null; current?: string | null; current_why?: string | null; rate?: string | null } | null;
}
export interface Card extends CardTop {
  source: string; total: number; blocked: number; unindexable: number; issues: Record<string, number> | null;
  gating: { own?: Gate[]; waiting?: Gate[]; beside?: Gate[] } | null; gate: { allowed: boolean; reason: string } | null;
  update: { state: string; says?: string; failure?: unknown } | null; cascade: { says?: string } | null;
  embed_device: string | null; embed_mode_file: string | null; embed_mode_note: string | null; embed_mode_choice: string | null;
  embed_select: { policy: 'smart' | 'all' } | null; embed_slices: EmbedSlices | null;
  embed_kinds: { text: boolean; images: boolean | null; mode_off: boolean } | null;
  share: boolean; shareable: boolean; share_refused: string | null; share_not_served: string | null;
  ask_again: { at: string; by: string } | null; asks_origin: boolean; last_discover_text: string; queue: number;
  embed_ready: number; embed_in_flight: number; embed_waiting: number; stage_rates: PerStage<number>;
  p2p: { counting?: boolean; covered_pct: number; open: number; parts: number; leads: number | null; left: number; peers: number; from_here: number; from_peers: number } | null;
  grow: { tag: string; one_archive: boolean; noun: string; nouns: string; total: number; held: number };
  grow_options: { name: string; label: string }[]; profile_mode: string; profile_parts: string[]; extras_offered: string[]; extras_held: string[];
  read_grow: { options: { name: string; label: string; figures?: number | null; records?: number | null }[]; held: 'all' | string[]; source: string | null; note: string | null } | null;
}
export interface AnnotationsCard {
  name: string; label: string; hidden: boolean; share: boolean; source: string; title?: string; summary?: string; kinds: string[];
  collection_id: string; target: string | null; snapshot: string; claims: number | null; note?: string; license: License; copy_state: CopyState | null;
  targets: { target: string | null; target_id: string; from_snapshot: string; target_label: string | null; applies_to_labels: string[] }[];
  methods: { name: string; label: string; summary: string; on: boolean; why?: string | null; last?: { snapshot: string; at?: string; against?: Record<string, string> } | null }[];
  cascade: { state?: string; says?: string } | null;
}
export interface Locked { name: string; label: string; source: string; reason: string; annotations: boolean; lock: boolean }
export interface Offer {
  collection_id: string; lineage_id: string; relation: string; title: string | null; plugin: string | null; summary: string | null;
  license: string | null; privacy: string | null; publication: string | null; first_seen: string | null; announced_by: string | null;
  superseded_by: string | null; codex_known: boolean; takeable: boolean; waiting: string;
  served_by: { key: string; address: string; snapshot_id: string; members: number }[];
}
export interface Reference {
  source: string; title?: string | null; license?: string | null; namespaces: string[]; tables: string[]; ack?: string | null; says?: string | null;
  version: number; synced_version: number | null; synced_at: number | null; src?: string | null; rows: Record<string, number> | null; credit?: string | null; shared: string;
}
export interface Archived {
  name: string; label: string; state: string; online: boolean; locked: boolean; annotations: boolean; where: string; owed: string[];
  progress: string | null; said: string | null; said_at: string | null; share: boolean; shareable: boolean; share_not_served: string | null;
  acts: { act: string; to: string; label: string }[];
}
export interface RunMode { state: string; label: string; says: string; runs: string[]; refused: string | null }
export interface Cards {
  shelves: Card[]; annotations: AnnotationsCard[]; locked: Locked[]; refused: { name: string; reason: string }[]; archive: Archived[];
  references: { sources: Reference[]; unreadable?: string }; offered: Offer[];
  plugins: string[]; plugin_recipes: Record<string, string>; counts_age: number; worker_state: string; node_mode: string; run_modes: RunMode[];
}
export interface Plan { title: string; lines: string[]; refusal: string | null; go: string }
export interface Job { id: number; state: string; error?: string | null; waiting?: string | null; result?: Record<string, unknown> | null }
export type Queued = Job & { cli?: string; decided?: string; missing?: string; preview?: ClaimsChecked };
export interface ClaimsChecked {
  claims: number; target_records_named: number; targets?: { target: string; from_snapshot: string }[]; target?: string; from_snapshot?: string;
  annotator?: string; by_type?: Record<string, number>; by_method?: Record<string, number>; parts: number; cli: string;
}
export interface ClaimsUpdate {
  added: number; changed: number; tombstoned: number; dropped_count?: number; snapshot_id: string; previous_id: string;
}
