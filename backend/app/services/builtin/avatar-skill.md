# Skill: pixel avatars (SynthSpark / icespark)

## What it is

An avatar is a **16x16 pixel grid**: 256 cells, each cell a palette index `0`-`7`.
It is stored as **text**, not as an image: no multipart upload, no file on disk
for the grid itself, no image library involved. The 8 colours are icespark's own palette.

This is an **optional built-in backend service**:

    mount prefix   /api/services/avatar
    enabled by     ICESPARK_AVATAR_ENABLED=true   (off by default)

If `GET /api/services/avatar/` returns 404, the deployment has not enabled it.
That is a normal state, not an error: the front end then falls back to the uploaded
image avatar, then to a face derived from the username.

## Auth

Writing uses the **backend user token**, exactly like any other `/api` call:

    POST /api/auth/token        # form-encoded: username=...&password=...
    -> { "access_token": "..." }
    Authorization: Bearer <access_token>

The server resolves **who you are from that token**; you never send a username.
Reads (`GET`) are public.

## Endpoints

    GET    /api/services/avatar/               all avatars (public)
    GET    /api/services/avatar/<username>     one avatar, or 404 (public)
    GET    /api/services/avatar/skill.md       this document
    POST   /api/services/avatar/               save the caller's avatar   (Bearer token)
    DELETE /api/services/avatar/               remove the caller's avatar (Bearer token)

    POST body — either form is accepted, whitespace and commas are ignored:

      { "rows": "00000000000000000000000000000000..." }              # 256 chars (preferred)
      { "rows": ["0000000000000000", "0000000000000000", ... ] }     # 16 x 16 chars

    Responses:

      GET  .../avatar/            { "version": 1, "avatars": { "<username>": { "rows": [16 x 16 chars], "userId": "...", "updatedAt": "ISO" } } }
      GET  .../avatar/<name>      { "username": "...", "rows": [...], "userId": "...", "updatedAt": "ISO" }
      POST .../avatar/            { "username": "...", "rows": [...], "userId": "...", "updatedAt": "ISO" }
      DELETE .../avatar/          { "username": "...", "removed": true | false }
      errors                      { "detail": "..." }

Note the trailing slash on the collection URLs (`.../avatar/`).

## The grid format

`rows[i]` is row `i` (16 chars); `rows[i][j]` is column `j`. Index -> colour:

    0 #FFFFFF paper    1 #F2FAFE blue100   2 #D6ECF8 blue200   3 #A8D8EF blue300
    4 #6FBCE0 blue400  5 #3D9BD0 blue500   6 #1B5A7D blue700   7 #123A52 ink

`0` is the white background. Only these 8 indices are accepted.

## Which avatar is shown

First hit wins:

    1. the uploaded image stored on the backend   (users.avatar_url)
    2. this pixel avatar                          (/api/services/avatar)
    3. a face derived from the username           (automatic fallback)

So after saving a grid you must **also clear any uploaded image**, otherwise the image
keeps winning and your grid never shows:

    PUT /api/users/me   Authorization: Bearer <token>   body: { "avatar_url": "" }

## Errors

    401  missing or invalid token
    400  bad grid; "detail" says exactly what is wrong. The message is in
         Chinese (the same one the web UI shows), e.g.
         {"detail":"点阵必须是 16 行 × 16 个 0-7 的字符：需要 256 个字符（16 行 × 16 个），现在是 240 个（刚好 15 行）"}
         Do not match on the wording; match on the status code.
    404  no avatar for that username (or the service is not enabled)
    500  the store file is not valid JSON (it is never silently overwritten)

## Example

    # 1. get a token (backend)
    curl -s -X POST http://HOST:8002/api/auth/token \
         -d 'username=NAME&password=PASSWORD'
    # -> {"access_token":"..."}  (call it $TOKEN)

    # 2. save a grid for yourself (this rows value is a valid 16x16)
    curl -s -X POST http://HOST:8002/api/services/avatar/ \
         -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
         -d '{"rows":"5555555665555555555665566556655555566556655665555556666666666555555555555555555555555555555555555511111111111155551777111177715555111111111111555511111111111155553333333333335555555555555555555555577777755555555555555555555555555555555555555555555555555555"}'
    # -> {"username":"NAME","rows":[...],"updatedAt":"..."}

    # 3. make it visible (drop any uploaded image)
    curl -s -X PUT http://HOST:8002/api/users/me \
         -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
         -d '{"avatar_url":""}'

    # 4. verify (public, no token needed)
    curl -s http://HOST:8002/api/services/avatar/<NAME>

A blank canvas is 256 zeros:

    {"rows":"0000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000"}

## Notes

    - Storage is one local file on the backend: <repo>/backend/avatars.local.json
      (gitignored; AVATAR_STORE_FILE overrides the path), keyed by username.
      Writes are atomic and serialised; a corrupt file is reported, never silently
      overwritten.
    - Only one avatar per username. There is no history.
    - `rows` is the source of truth; hand-edit it freely.
