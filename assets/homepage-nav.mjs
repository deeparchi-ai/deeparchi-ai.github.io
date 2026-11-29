// Enhance the existing Chinese homepage links; site.mjs still owns disclosure toggling.
export const NAV_LIMITS = Object.freeze({maxLinks: 5, maxSections: 4, minIndicator: 44, maxIndicator: 160});
export const MENU_STORAGE_KEY = 'deeparchi.homepage.nav.open.v1';

export function initHomepageNavigation() {
  if (document.documentElement.lang !== 'zh-CN' || !document.body.classList.contains('homepage')) return;
  const nav = document.querySelector('#nav-links');
  const menu = document.querySelector('.menu-button');
  const header = document.querySelector('.site-header');
  if (!nav || !menu || !header) return;
  const links = [...nav.querySelectorAll('a[href]')];
  const sectionLinks = links.filter(link => link.hash.startsWith('#') && document.getElementById(link.hash.slice(1)));
  // A larger/different information architecture needs review, not silent truncation.
  if (links.length > NAV_LIMITS.maxLinks || sectionLinks.length !== NAV_LIMITS.maxSections) return;
  const sections = sectionLinks.map(link => document.getElementById(link.hash.slice(1)));
  const mobile = matchMedia('(max-width:600px)'); // Match the existing menu breakpoint.
  const indicator = document.createElement('span');
  indicator.className = 'nav-indicator';
  indicator.setAttribute('aria-hidden', 'true');
  indicator.hidden = true;
  nav.append(indicator);
  let current = null;
  let scheduled = false;
  const isOpen = () => menu.getAttribute('aria-expanded') === 'true';
  const remember = () => {
    try { localStorage.setItem(MENU_STORAGE_KEY, isOpen() ? '1' : '0'); }
    catch { /* Storage denied/full: navigation remains usable for this page. */ }
  };
  const close = () => { if (isOpen()) menu.click(); };
  const paint = () => {
    if (!current || !nav.getClientRects().length) { indicator.hidden = true; return; }
    const width = Math.min(NAV_LIMITS.maxIndicator, Math.max(NAV_LIMITS.minIndicator, current.offsetWidth));
    const x = Math.max(0, Math.min(current.offsetLeft, nav.clientWidth - width));
    const y = Math.max(0, Math.min(current.offsetTop + current.offsetHeight - 2, nav.clientHeight - 2));
    indicator.style.width = `${width}px`;
    indicator.style.transform = `translate(${x}px, ${y}px)`;
    indicator.hidden = false;
  };
  const select = link => {
    current = link;
    sectionLinks.forEach(item => {
      if (item === link) item.setAttribute('aria-current', 'location');
      else item.removeAttribute('aria-current');
    });
    paint();
  };
  const update = () => {
    scheduled = false;
    // Existing anchor scroll-padding is 124px; use the same reading boundary.
    const boundary = Math.max(124, header.getBoundingClientRect().bottom + 20);
    let index = -1;
    sections.forEach((section, i) => { if (section.getBoundingClientRect().top <= boundary + 1) index = i; });
    if (scrollY + innerHeight >= document.documentElement.scrollHeight - 2) index = sections.length - 1;
    select(index < 0 ? null : sectionLinks[index]);
  };
  const schedule = () => {
    if (!scheduled) { scheduled = true; requestAnimationFrame(update); }
  };
  menu.addEventListener('click', () => { remember(); schedule(); });
  menu.addEventListener('keydown', event => {
    if (!mobile.matches || !['ArrowDown', 'ArrowUp'].includes(event.key)) return;
    event.preventDefault();
    if (!isOpen()) menu.click();
    (event.key === 'ArrowDown' ? links[0] : links.at(-1)).focus();
  });
  nav.addEventListener('keydown', event => {
    const index = links.indexOf(document.activeElement);
    if (index < 0) return;
    const directions = {ArrowRight: 1, ArrowDown: 1, ArrowLeft: -1, ArrowUp: -1};
    let next;
    if (Object.hasOwn(directions, event.key)) next = (index + directions[event.key] + links.length) % links.length;
    else if (event.key === 'Home') next = 0;
    else if (event.key === 'End') next = links.length - 1;
    else return; // Native Tab / Shift+Tab / Enter remain intact.
    event.preventDefault();
    links[next].focus();
  });
  nav.addEventListener('click', event => {
    const link = event.target.closest('a');
    if (!links.includes(link)) return;
    if (sectionLinks.includes(link)) select(link);
    remember(); // site.mjs has already closed the disclosure for a link click.
    if (mobile.matches && nav.contains(document.activeElement)) menu.focus({preventScroll: true});
  });
  document.addEventListener('keydown', event => {
    if (event.key === 'Escape') { remember(); schedule(); }
  });
  document.addEventListener('click', event => {
    if (mobile.matches && !header.contains(event.target)) close();
  });
  header.addEventListener('focusout', event => {
    // focusout precedes focusin: a microtask can observe body between the two.
    if (event.relatedTarget && header.contains(event.relatedTarget)) return;
    setTimeout(() => { if (mobile.matches && !header.contains(document.activeElement)) close(); }, 0);
  });
  mobile.addEventListener('change', () => { close(); schedule(); });
  window.addEventListener('scroll', schedule, {passive: true});
  window.addEventListener('resize', schedule, {passive: true});
  window.addEventListener('hashchange', schedule);
  window.addEventListener('pageshow', schedule);
  // Persist only the mobile disclosure preference, never section/scroll, width or order.
  try {
    if (mobile.matches && localStorage.getItem(MENU_STORAGE_KEY) === '1' && !isOpen()) menu.click();
  } catch { /* Unavailable or malformed storage falls back to the existing closed menu. */ }
  document.fonts.ready.then(schedule);
  schedule();
}

if (typeof document !== 'undefined') initHomepageNavigation();
