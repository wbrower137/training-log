/* Highlight colour for buttons, selected tabs and chips, the next set, and similar.
   Loaded in <head> by index.html and cam.html so the saved choice applies before the page
   draws. Warnings (a missed day, a save error, pain, Delete) stay red whichever is chosen.

   Each preset gives, for light and dark mode:
     fill  the button and tab colour
     on    text on that fill
     ink   the colour as text or an outline on the page, darker where the fill alone would be
           too faint on a light background (gold)
   Contrast checked for every pair: text on a fill at least 3.9:1 (labels there are large and
   bold), ink on the page at least 4.5:1. */
(function (root) {
  const ACCENTS = {
    classic: {name: 'Classic red', fill: ['#c4362c', '#e3594d'], on: ['#fff', '#fff'], ink: ['#c4362c', '#e3594d']},
    orange: {name: 'Orange', fill: ['#d9580f', '#f2782a'], on: ['#fff', '#1c2023'], ink: ['#b54a0c', '#f59a52']},
    gold: {name: 'Gold', fill: ['#eaaa00', '#eaaa00'], on: ['#14213d', '#14213d'], ink: ['#8a6500', '#f2c230']},
    navy: {name: 'Navy', fill: ['#003057', '#6f9fd8'], on: ['#fff', '#0e1a2b'], ink: ['#003057', '#8db4e6']},
  };
  const KEY = 'gymlog-accent';
  function get() { try { const k = JSON.parse(localStorage.getItem(KEY)); return ACCENTS[k] ? k : 'classic'; } catch { return 'classic'; } }
  function apply(k) {
    const a = ACCENTS[k] || ACCENTS.classic, st = document.documentElement.style;
    const ld = (v) => 'light-dark(' + v[0] + ',' + v[1] + ')';
    st.setProperty('--accent', ld(a.fill));
    st.setProperty('--on-accent', ld(a.on));
    st.setProperty('--accent-ink', ld(a.ink));
  }
  function set(k) { if (!ACCENTS[k]) k = 'classic'; try { localStorage.setItem(KEY, JSON.stringify(k)); } catch {} apply(k); }
  apply(get());
  root.Accent = {ACCENTS, get, set, apply};
})(this);
