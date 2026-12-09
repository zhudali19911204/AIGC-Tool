const paths = {
  star:'<path d="m12 3 2.8 5.7 6.3.9-4.6 4.4 1.1 6.3-5.6-3-5.6 3 1.1-6.3L3 9.6l6.2-.9z"/>',
  clap:'<path d="m3 9 17-5-1-3L2 6zM4 10h16v10H4zM6 5l3 2m3-4 3 2m-6 9 4 2-4 2z"/>',
  plus:'<path d="M12 5v14M5 12h14"/>',
  board:'<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M3 10h18M11 10v10"/>',
  script:'<path d="M6 3h9l4 4v14H6zM14 3v5h5M9 12h7m-7 4h5"/>',
  queue:'<rect x="3" y="5" width="13" height="4" rx="1"/><path d="M4 13h8m-8 4h6"/><circle cx="17" cy="16" r="4"/><path d="M17 14v2l1 1"/>',
  folder:'<path d="M3 7V5a1 1 0 0 1 1-1h5l2 3h9a1 1 0 0 1 1 1v11H3z"/>',
  sliders:'<path d="M5 4v6m0 4v6m7-16v12m0 3v2m7-17v2m0 5v10M2 11h6m1 6h6m1-9h6"/>',
  pencil:'<path d="m14 5 5 5M4 20l5-1L20 8a2 2 0 0 0-5-5L4 14z"/>',
  export:'<path d="M12 15V3m-5 5 5-5 5 5M4 14v6h16v-6"/>',
  monitor:'<rect x="3" y="4" width="18" height="13" rx="2"/><path d="M12 17v3m-5 0h10"/>',
  play:'<path d="m7 4 13 8-13 8z"/>', pause:'<path d="M7 5h3v14H7zm7 0h3v14h-3z"/>',
  volume:'<path d="m3 9 4 0 5-4v14l-5-4H3zm12 1a4 4 0 0 1 0 5m3-8a8 8 0 0 1 0 11"/>',
  mute:'<path d="m3 9 4 0 5-4v14l-5-4H3zm13 1 5 5m0-5-5 5"/>',
  full:'<path d="M4 10V4h6m4 0h6v6m0 4v6h-6m-4 0H4v-6"/>',
  film:'<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M7 4v16m10-16v16M3 9h4m-4 6h4m10-6h4m-4 6h4"/>',
  clock:'<circle cx="12" cy="12" r="9"/><path d="M12 6v6l4 2"/>',
  ratio:'<rect x="3" y="6" width="18" height="12" rx="2"/><path d="M6 11V9h3m6 6h3v-2"/>',
  spark:'<path d="m12 3 2.5 6.5L21 12l-6.5 2.5L12 21l-2.5-6.5L3 12l6.5-2.5zM20 2v4m-2-2h4"/>',
  check:'<path d="m5 12 4 4L19 6"/>', cloud:'<path d="M7 17a5 5 0 0 1-1-10 6 6 0 0 1 11-1 5 5 0 0 1 2 10m-9-3 3 3 6-6"/>',
  image:'<rect x="3" y="3" width="18" height="18" rx="2"/><path d="m3 17 5-5 4 4 4-6 5 7"/><circle cx="8" cy="8" r="1"/>',
  close:'<path d="m6 6 12 12M18 6 6 18"/>', left:'<path d="m15 5-7 7 7 7"/>',right:'<path d="m9 5 7 7-7 7"/>',
  trash:'<path d="M4 6h16M8 6V3h8v3m-10 0 1 15h10l1-15m-8 4v7m4-7v7"/>',
  file:'<path d="M5 3h10l4 4v14H5zM14 3v5h5"/>', camera:'<rect x="3" y="6" width="12" height="12" rx="2"/><path d="m15 10 6-3v10l-6-3"/>',
  download:'<path d="M12 3v12m-5-5 5 5 5-5M4 17v3h16v-3"/>', layers:'<path d="m12 3 10 6-10 6L2 9zm-10 11 10 6 10-6"/>',
  key:'<circle cx="8" cy="9" r="4"/><path d="m11 12 9 9m-3-3 3-3m-6 0 2-2"/>'
};
export function icon(name) { return '<svg viewBox="0 0 24 24" aria-hidden="true">'+(paths[name]||paths.film)+'</svg>'; }
export function paintIcons(root=document) {
  for (const el of root.querySelectorAll('[data-icon]')) el.innerHTML=icon(el.dataset.icon);
}
