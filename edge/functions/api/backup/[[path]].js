// /api/backup and everything under it: encrypted off-site copies of the app's database (functions/_lib/backup.js).
// Authorization: Bearer <BACKUP_TOKEN>.
import { backup } from "../../_lib/backup.js";

export async function onRequest(context) {
  return backup(context);
}
