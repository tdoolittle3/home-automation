# World: admin pages

Manage the worlds and everything in them from a phone: `http://192.168.0.13:8770/admin/`, or **Manage
worlds** on the world's start card. It works on the LAN or the tailnet, and on a desktop too.

Part of [the world docs](../world.md). The routes behind it are in [several worlds](worlds.md).

## Using it

- **World name (top left):** switch worlds, make a new one, rename or remove the current one, sign out.
  A new world starts with the ground of the one you are in (landmarks and scenery, no assets) or empty.
- **In world:** every asset with a picture. Tap one to move, copy, rename or remove it.
- **Removed:** what was shot or removed, with who and when. Restore it here, or move or copy it to another
  world. This covers both assets still in `world.json` and older ones from the graveyard.
- **Select:** do the same to several assets at once.
- **Walk:** opens the current world in 3D.

Before one asset is moved, the page says what will differ on arrival: a new name when the old one is taken
there, or plain coordinates when its landmark doesn't exist there.

Nothing here erases an asset. **Remove** can be undone, and a removed world's folder
[stays on the server](worlds.md#on-disk). Deleting for good is only in the
[API](api.md#write-api) (`DELETE /api/assets/:name`).

## Signing in

Looking needs no sign-in, like the rest of the world. The first change asks for the world token
(`WORLD_TOKEN` in the stack's `.env`, saved in Vaultwarden) and then goes ahead. The device stays signed in
for 180 days.

- The page sends the token once, to `POST /api/session`. The server answers with an `HttpOnly` cookie: an
  expiry date signed with the token. Scripts can't read it, and the token isn't in it.
- The cookie only counts together with an `X-World-Admin` header, which pages from other services on
  ladybird can't send. Without that, any of them could make changes through a signed-in phone.
- **To sign every device out,** change `WORLD_TOKEN` and run `docker compose up -d`. worldsmith picks up the
  new token in the same step.
- After 10 wrong tokens in a minute, sign-in pauses for up to a minute.
- Over plain http, someone listening on the Wi-Fi could read the token or the cookie. The tailnet is
  encrypted, and [HTTPS](deploy.md#https-optional) also works.

## Pictures

Thumbnails come from the [preview renderer](api.md#preview-thumbnails), which draws one at a time. The page
asks for two at once, only for cards near the screen, and tries again when the renderer is busy. The first
visit after a restart fills in slowly; after that they come from cache. Without the renderer, cards show a
cube and everything else works.

The page is plain HTML, CSS and JS in `stacks/world/public/admin/`, with no build step.
