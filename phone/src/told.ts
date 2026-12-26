/** WHAT THE READER WAS TOLD, and when: a file of the app's own, which Android
 *  gives no other app and no backup takes (app.json, allowBackup). It says where
 *  they have been, so it is not sent anywhere and can be forgotten. */
import { File, Paths } from 'expo-file-system';
import type { Level, Memory } from './guide.ts';

type All = Record<string, { level: Level; at: number }>;
export class ToldFile implements Memory {
  private readonly file = new File(Paths.document, 'told.json');
  private all: All;
  constructor() { try { this.all = this.file.exists ? JSON.parse(this.file.textSync()) as All : {}; } catch { this.all = {}; } }
  get count(): number { return Object.keys(this.all).length; }
  of(key: string) { return this.all[key] ?? null; }
  set(key: string, level: Level, at: number): void { this.all[key] = { level, at }; this.write(); }
  forget(): void { this.all = {}; this.write(); }
  private write(): void {
    try { this.file.create({ overwrite: true }); this.file.write(JSON.stringify(this.all)); } catch { /* a full phone: it is known until the app ends */ }
  }
}
