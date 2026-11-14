// Naming a photo or a file attached in the app, as the server's
// apps.files.attaching.file_name does: the name it came with, or, for a
// name that says nothing ("image.png" from a paste), "Photo 2026-11-13
// 0930.png". The daemon then numbers it if that's taken.

const GENERIC = new Set([
  'image',
  'photo',
  'file',
  'blob',
  'download',
  'untitled',
]);

export function attachName(name: string, now = new Date()): string {
  const base = name.replace(/\\/g, '/').split('/').at(-1) ?? '';
  const dot = base.lastIndexOf('.');
  const stem = (dot > 0 ? base.slice(0, dot) : base).trim();
  let ext = dot > 0 ? base.slice(dot).toLowerCase() : '';
  if (ext === '.jpeg') ext = '.jpg';
  if (stem && !GENERIC.has(stem.toLowerCase())) return stem + ext;
  const pad = (n: number) => String(n).padStart(2, '0');
  const when = `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())} ${pad(now.getHours())}${pad(now.getMinutes())}`;
  return `${ext === '.pdf' ? 'File' : 'Photo'} ${when}${ext}`;
}
