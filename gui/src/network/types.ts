export interface Seeded { collection: string | null; torrents: number; files: number; bytes: number; uploaded: number; peers: number; states: string[]; magnet: string | null; peer_hint: string }
export interface Torrent {
  name?: string; slice?: string; info_hash?: string; files?: number; bytes?: number; uploaded?: number; peers?: number;
  error?: string; paused?: boolean; checking?: boolean; seeding?: boolean;
}
export interface Members { rows: Torrent[]; total: number }
export interface Bandwidth {
  totals: { down: number; up: number }; downloads: { collection: string; bytes_per_s: number }[];
  worker: { reporting: boolean; age_seconds: number | null; max_age_seconds: number };
  seeding: { collections: Seeded[]; torrents: number; at: number | null; age_seconds: number | null };
  limits: { schedule: string | null; schedule_factor: number; down: number | null; up: number | null; override: number | null };
}
export interface Identity { identity: string; from: string; custom: boolean; peer_id: string | null; user_agent: string; max_chars: number }
