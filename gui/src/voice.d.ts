/** The voice (app/static/voice.js, voiceprint.js) and the debug log's times
 *  (debug.js) are scripts of their own, met through the window: they find the
 *  page's elements by id and call these. */
interface LouiseVoice {
  asking(): void;
  answerCleared(): void;
  answerGrew(lang: string | null): void;
  answerReady(lang: string | null): void;
  answerTail(lang: string | null): boolean;
  question(on: boolean): void;
  handsFree: { on(): boolean };
}
interface Window {
  louiseVoice?: LouiseVoice;
  louiseWakeName?: string;
  louiseSpeaker?: { followups?: boolean } | null;
  louiseDebug?: { painted(name: string, start: number): void };
  go(): Promise<unknown>;
  abortAsk(): Promise<void>;
  answerSource(): string;
  fitQuestion(): void;
  followupChoices(): number;
  followupText(n: number): string | null;
  pickFollowup(n: number): boolean;
  toast(message: string): void;
}
