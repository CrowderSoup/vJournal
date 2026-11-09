# Review notes on the native app spec (Nov 8, 2026)

1. **Seq ordering.** A bigserial `seq` assigned inside the write transaction can commit out of order, so a client may advance its cursor past a seq that appears later. Either expose only rows below a safe "committed up to" watermark, or write the change log through a single serialized writer.
2. **Watcher echo.** When the daemon atomically writes a pulled file, the watcher sees that write and could mark it dirty. Remember the hash just written and ignore watcher events that match it.
3. **Path case and Unicode.** macOS/Windows are case-insensitive by default; Linux and the server aren't. `Note.md` vs `note.md` collide on some devices, and Unicode normalization (NFC vs NFD) differs. Normalize paths and define server-side collision handling.
4. **List edge cases.** Beyond same-field last-writer-wins, define: item deleted on one side and edited on the other (edit wins, like notes), and item moved to a different section on one side while edited on the other.
5. **Read-only shares.** Read-only file permissions won't stop every editor (some save by delete-and-recreate). Keep the revert + conflict-copy fallback; don't rely on permissions alone.
6. **Retention and pruning.** Never prune a revision that's still some device's base, or the base needed by the 410 full-resync path, until that device has moved past it. Pruning checkbox-tap revisions down to periodic snapshots fits this.
7. **Conflict copies.** `Note (conflict, <device>, <date>).md` becomes a new file with its own id on the server. Mark it in frontmatter, e.g. `conflict_of: <id>`, so the app can badge and group it with the original.

Extra Phase 0 done-criterion: an offline device returns after the change log has passed retention (410) and recovers without losing local edits.
