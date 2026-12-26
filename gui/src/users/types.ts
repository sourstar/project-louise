export interface Reader { hide_collections: string[]; hide_annotations: string[]; voices: string[] }
export interface Account extends Reader {
  name: string; role: 'admin' | 'user'; state: string; created: string; expires: string | null; last_seen: string | null;
  first_name: string | null; last_name: string | null; debug: boolean;
}
export interface Choice { id: string; name: string; label: string; hidden_everywhere: boolean }
export interface UsersAnswer {
  users: Account[]; guest: Reader; collections: Choice[]; annotations: Choice[];
  voices: { name: string; voice: string; language: string | null }[]; default_voice: string | null;
}
