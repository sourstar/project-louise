import { useEffect, type ReactNode } from 'react';
import { Store, useStore } from '../store';

/** One dialog at a time, over any page: `showModal('its title', <Something/>)`.
 *  `closed` is told when it goes, however it goes. */
const modals = new Store<{ label: string; open: ReactNode; closed?: () => void }>({ label: '', open: null });
export const showModal = (label: string, open: ReactNode, closed?: () => void): void => {
  hideModal();
  modals.set({ label, open, closed });
};
export const hideModal = (): void => {
  const { closed } = modals.get();
  modals.set({ open: null, closed: undefined });
  closed?.();
};

export function Modal({ label, close, children }: { label: string; close: () => void; children: ReactNode }) {
  useEffect(() => {
    const escape = (e: KeyboardEvent) => { if (e.key === 'Escape') close(); };
    addEventListener('keydown', escape);
    return () => removeEventListener('keydown', escape);
  }, [close]);
  return (
    <div id="modal-backdrop" style={{ display: 'flex' }} onClick={e => { if (e.target === e.currentTarget) close(); }}>
      <div className="inner" id="modal-inner" role="dialog" aria-modal="true" aria-label={label}>{children}</div>
    </div>
  );
}

export function OpenModal() {
  const { label, open } = useStore(modals);
  return open ? <Modal key={label} label={label} close={hideModal}>{open}</Modal> : null;
}

/** WHAT DISCARDS WORK ASKS FIRST (operator, 2026-11-02: "add a confirmation
 *  step with a warning on the effect, to prevent accidental clicks"). Cancel
 *  has the focus: Enter, or a second stray tap, does nothing. */
export function confirm(title: string, body: ReactNode, go: string, calm = false): Promise<boolean> {
  return new Promise(done => {
    let yes = false;
    showModal(title, <>
      <h2>{title}</h2>
      {body}
      <div className="actions">
        <button className="primary" id="confirm-cancel" autoFocus onClick={hideModal}>Cancel</button>
        <button className={calm ? undefined : 'danger'} id="confirm-go" onClick={() => { yes = true; hideModal(); }}>{go}</button>
      </div>
    </>, () => done(yes));
  });
}
