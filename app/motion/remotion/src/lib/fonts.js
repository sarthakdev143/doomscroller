import { loadFont as anton } from '@remotion/google-fonts/Anton';
import { loadFont as mont } from '@remotion/google-fonts/Montserrat';
import { loadFont as noto } from '@remotion/google-fonts/NotoSansDevanagari';
import { loadFont as emoji } from '@remotion/google-fonts/NotoColorEmoji';

const a = anton('normal', { weights: ['400'], subsets: ['latin'] });
const m = mont('normal', { weights: ['700', '800', '900'], subsets: ['latin'] });
const d = noto('normal', { weights: ['700', '800'], subsets: ['devanagari', 'latin'] });
const e = emoji('normal', { weights: ['400'], subsets: ['emoji'] });

export const ready = Promise.all([a, m, d, e].map(f => f.waitUntilDone()));
const EMOJI = e.fontFamily;
// Hindi and Marathi are both written in Devanagari: no capitals, and Anton has none of its letters.
export const deva = lang => lang === 'hi' || lang === 'mr';
export const FONTS = {
  display: `${a.fontFamily}, ${d.fontFamily}, ${EMOJI}`,
  ui: `${m.fontFamily}, ${d.fontFamily}, ${EMOJI}`,
  deva: `${d.fontFamily}, ${m.fontFamily}, ${EMOJI}`,
  emoji: EMOJI,
  // The face that measureText gets for a given language and role (Anton has no Devanagari).
  pick: (lang, role) => deva(lang) ? { family: `${d.fontFamily}, ${EMOJI}`, weight: '800' }
    : role === 'display' ? { family: `${a.fontFamily}, ${EMOJI}`, weight: '400' } : { family: `${m.fontFamily}, ${EMOJI}`, weight: '900' },
};
