# Sync Privacy

HANNAH has two sync paths. Neither ever carries a provider key, a token or a session.

## Account sync (the app)

Signed in, the web, desktop and phone apps sync through your account on the HANNAH server you use: your memories, chats, knowledge, preferences and the rest listed in [SYNC.md](./SYNC.md). The data is stored in the operator's database, readable by that server (it is not end-to-end encrypted), and only your own signed-in sessions can read or change it. Developer API keys can't. What stays on each device, and why, is in [SYNC.md](./SYNC.md#what-syncs-and-what-stays-on-this-device).

## Encrypted memory sync (HANNAH OS)

HANNAH OS can sync its memory end-to-end encrypted through `GET`/`POST /api/sync/memory` ([`server/cloud-sync.js`](../server/cloud-sync.js), used by `hannah-os/platform/hannah_os/memory_sync.py`). The server stores and returns opaque envelopes and never decrypts them.

### What the server can see
- Opaque ciphertext blobs (AES-256-GCM, with a key derived from your sync passphrase by PBKDF2-SHA-256, 310,000 rounds).
- The sync id (itself derived from the passphrase, so it reveals nothing), the version, when it was stored and how large it is.

### What the server cannot see
- Decrypted memory contents.

Envelopes are kept in the database when `DATABASE_URL` is set, otherwise in memory until the server restarts. Use a long passphrase: anyone allowed to call the server who knows the sync id can download the envelope, but not read it.

The standalone passphrase relay (`server/sync-relay.js`) and the app modules that used it were removed: no screen used them, and signed-in devices sync through the account instead.
