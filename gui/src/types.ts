/** What the public API answers, as far as the pages read it (05 §5.3, 07 §7.4).
 *  A client ignores the keys it does not know, so this is not all of it. */

export interface Me {
  name: string | null;
  role: 'admin' | 'user' | 'guest' | null;
  login_required: boolean;
  title: string;
  debug?: boolean;
}

export interface Language { code: string; name: string; says: string }
interface Limit { default: number; max: number }

export interface Options {
  /** Whether a collection can be searched by its pictures. */
  image_search?: boolean;
  collections: { name: string; label: string }[];
  annotations: { name: string; label: string; title: string; from_snapshot: string; applies_to_labels: string[] }[];
  voice: { input: { available: boolean }; output: { available: boolean } };
  wake_name: string;
  speaker_offered: boolean;
  result_languages: Language[];
  answer_default: string;
  limits: { results: Limit; rerank_depth: Limit };
}

export interface Attribution { by: string; updated?: string; license?: string; link?: string }
export interface Accuracy {
  text: string; measured?: boolean; scored?: string | number; stratum?: Record<string, string>;
}
export interface Plate {
  kind: 'img' | 'link' | 'download' | 'none';
  hash?: string; href?: string; caption?: string; preview?: boolean; media_type?: string; size?: string; why?: string;
}
export interface Pictures {
  preview?: { url: string; hash: string; by?: string; credit?: string } | null;
  downloads?: { url: string; media_type?: string; credit?: string }[];
  link?: string | null; at?: string; away?: boolean;
}
export interface Described {
  by: string; says?: string; title?: string; stale?: boolean; source_uid?: string; source_collection?: string;
  accuracy?: Accuracy; pictures?: Pictures; attribution?: Attribution;
}

export interface Hit {
  place: number; uid: string; chunk_id: string; collection: string;
  title?: string; authors?: string; lang?: string; text?: string; chapter?: string; genre?: string;
  first_published?: string | number; first_published_by?: string;
  work?: { kind: string; basis: string } | null;
  moved_by?: { weight: string; from: number; to: number; credits?: string[] }[];
  sources?: string[]; origin_url?: string | null;
  editions?: { uid: string; lang?: string; title?: string; held?: boolean; chunk_id?: string; rank?: number }[];
  annotations?: {
    claim: string; type: string; relation?: string; state: string;
    record: { uid: string; title?: string; lang?: string; held?: boolean }; method?: { id: string } | string;
  }[];
  plates?: Plate[]; pictures?: Pictures; described?: Described; found_by?: string[]; attribution?: Attribution;
  matched_figure?: { url?: string };
  merged?: { chunk_id: string; collection?: string; text?: string; described?: Described }[];
  producer_key?: string; verified_on_use?: string; verification_cosine?: number;
}

export interface Withheld { collection?: string | null; collection_id?: string; leg?: string; reason: string }
export interface Fact {
  entity_id: string; label?: string; kind?: string;
  via?: { on?: string; from: string; link: string } | null; fields?: Record<string, unknown>;
}

export interface SearchAnswer {
  lists: { hits: Hit[] }[];
  facts?: Fact[];
  facts_withheld?: { entity_id: string; table: string; pinned: number; reached: number }[];
  withheld?: Withheld[]; legs_withheld?: Withheld[]; rerank_withheld?: Withheld[];
  timings?: Record<string, unknown>;
  translations?: Record<string, unknown>;
  language?: { every?: boolean; scope?: string; by?: string; only?: string[]; status?: string };
  kind_applied?: 'all' | 'facts' | 'literature'; kind_by?: string;
  left_out?: { count?: number; by_basis?: Record<string, number>; not_applied?: string[] };
  versions?: {
    limit: number; timeout_s: number;
    fetches?: { status: string; version?: string; act?: string; language?: string; collection?: string; why?: string }[];
  } | null;
  catalog?: { title: string; lang?: string }[];
  searched_as?: string; condense?: { by: string };
}

export interface Document {
  collection: string; label: string; source: string; highlights: string[];
  header: {
    uid: string; title: string; lang: string; reference: string; origin_url?: string | null; text_from?: string | null;
    attribution?: Attribution;
  };
  chunks: Chunk[];
}
export type Part = { text: string; note?: string | number };
export interface Chunk {
  seq: number; chunk_id: string; text: string; parts?: Part[]; moved?: boolean;
  chapter?: string; chapter_parts?: Part[]; plates?: Plate[];
}
export interface Turn { role: 'user' | 'assistant'; content: string }

export interface Connect { base: string; token: string | null; models: string[]; users_exist: boolean; master: boolean }
export interface DebugStatus { recording: boolean; bytes: number; cap_bytes: number }
export interface DebugTimes { first_ms?: number | null; ms?: number | null; size?: number | null }
export interface DebugEntry extends DebugTimes {
  kind: string; at: number; path?: string; name?: string; method?: string; status?: number; cut?: boolean; browser?: DebugTimes;
}
