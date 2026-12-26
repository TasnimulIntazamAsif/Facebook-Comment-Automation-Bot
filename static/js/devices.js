// Device groups (one per IP range): names, counts and mixing phones from several groups.
// A device here is {ip, selected, group}; group is null for phones outside every range.
const NO_GROUP = 'No group';

const groupKey = d => d.group || NO_GROUP;

/** Group names in the configured order, then "No group" if some phone has none */
function groupNames(devices, groups) {
  const used = new Set(devices.map(groupKey));
  const names = groups.map(g => g.name);
  if (used.has(NO_GROUP)) names.push(NO_GROUP);
  return names;
}

/** Phones of one group sorted by which to use first: already selected, then free, then busy. Offline ones are left out. */
function usable(devices, name, online, busy) {
  const rank = d => (d.selected ? 0 : 2) + (busy[d.ip] ? 1 : 0);
  return devices.filter(d => groupKey(d) === name && online.has(d.ip)).sort((a, b) => rank(a) - rank(b));
}

/** Select exactly n online phones of one group. Returns how many it could select. */
function selectInGroup(devices, name, n, online, busy) {
  const list = usable(devices, name, online, busy);
  const chosen = new Set(list.slice(0, Math.max(0, n)));
  devices.filter(d => groupKey(d) === name).forEach(d => { d.selected = chosen.has(d); });
  return chosen.size;
}

/** Select qty online phones, taking turns between the groups; free phones before busy ones. Returns how many. */
function selectMixed(devices, names, qty, online, busy) {
  devices.forEach(d => { d.selected = false; });
  let picked = 0;
  for (const wantBusy of [false, true]) {
    const queues = names.map(n => usable(devices, n, online, busy).filter(d => !d.selected && !!busy[d.ip] === wantBusy));
    while (picked < qty && queues.some(q => q.length)) {
      for (const q of queues) {
        if (picked < qty && q.length) { q.shift().selected = true; picked++; }
      }
    }
  }
  return picked;
}

/** Table cell content: the group name of the phone with its IP below it */
function deviceNameHtml(ip, info) {
  const label = info && info[ip] && info[ip].group ? info[ip].label : null;
  return label
    ? `<div class="text-sm font-medium text-slate-800 dark:text-slate-200">${escapeHtml(label)}</div><div class="font-mono text-xs muted">${escapeHtml(ip)}</div>`
    : `<span class="font-mono text-xs">${escapeHtml(ip)}</span>`;
}

/** "10-24, 30" -> [10, ..., 24, 30]; throws on anything that isn't 1-254 */
function parseNumbers(text) {
  const out = [];
  for (const part of text.split(',').map(p => p.trim()).filter(Boolean)) {
    const m = part.match(/^(\d{1,3})(?:\s*-\s*(\d{1,3}))?$/);
    const from = m ? +m[1] : 0, to = m ? +(m[2] || m[1]) : 0;
    if (from < 1 || to > 254 || from > to) throw new Error(`"${part}" is not a number or range between 1 and 254`);
    for (let n = from; n <= to; n++) out.push(n);
  }
  if (!out.length) throw new Error('Enter the last number of each phone\'s IP, e.g. 10-24');
  return [...new Set(out)];
}
