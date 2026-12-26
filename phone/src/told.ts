/** WHO IS LISTENING AND WHAT EACH WAS TOLD: a file of the app's own, which
 *  Android gives no other app and no backup takes (app.json, allowBackup). It
 *  says where people have been, so it is not sent anywhere and can be forgotten. */
import { File, Paths } from 'expo-file-system';
import type { Kept } from './company.ts';

const own = (name: string): Kept => {
 const file = () => new File(Paths.document, name);
 return {
  read() { try { const f = file(); return f.exists ? JSON.parse(f.textSync()) as unknown : null; } catch { return null; } },
  write(all) { try { const f = file(); f.create({ overwrite: true }); f.write(JSON.stringify(all)); } catch { /* a full phone: it is known until the app ends */ } },
 };
};
export const toldFile = own('told.json');
/** What the reader chose to search (choices.ts). */
export const choicesFile = own('choices.json');
