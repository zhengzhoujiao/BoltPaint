# Production deployment

This deployment joins the existing `bolt_net` Docker network. The public
Nginx gateway forwards `/boltPaint/` and `/bpManage/` to
`http://boltpaint_gateway:80`, preserving the URI and forwarding `Host`,
`X-Real-IP`, `X-Forwarded-For`, and `X-Forwarded-Proto`.

Deploy the checkout in a directory managed by your deployment account.

Build both frontends before uploading:

```sh
npm ci --prefix webApp
npm run build --prefix webApp
npm ci --prefix manage
npm run build --prefix manage
```

Create a private root `.env` with `MONGO_ROOT_USERNAME` and
`MONGO_ROOT_PASSWORD`, and a private `backend/.env.production` with:

```dotenv
APP_ENV=prod
MONGODB_URL=mongodb://USERNAME:PASSWORD@mongodb:27017/?authSource=admin
MONGODB_DB_NAME=bolt_painting
PASSWORD_ENCRYPTION_KEY=REPLACE_WITH_RANDOM_SECRET
INITIAL_ADMIN_USERNAME=admin
INITIAL_ADMIN_PASSWORD=REPLACE_WITH_STRONG_PASSWORD
INITIAL_TEST_USER_PASSWORD=REPLACE_WITH_DIFFERENT_STRONG_PASSWORD
CORS_ORIGINS=https://example.com
PUBLIC_BASE_URL=https://example.com
OBJECT_STORAGE_DIR=/data/media
SMS_ENABLED=true
```

Use URL-safe database credentials or percent-encode them in `MONGODB_URL`.
Restrict both environment files to mode `600`. Never rotate MongoDB's
environment password without updating the database user's password too.
Store initial administrator credentials in your private secret manager.
Remove initialization passwords from the runtime environment after setup.

Start or update the deployment:

```sh
docker compose -f docker-compose.production.yml up -d --build
docker compose -f docker-compose.production.yml ps
docker compose -f docker-compose.production.yml logs --tail=100 backend
```

Validate and reload the existing public gateway after deployment, especially
if the application gateway container is recreated and receives a new IP:

```sh
docker exec bolt_nginx nginx -t
docker exec bolt_nginx nginx -s reload
```

Keep gateway configuration backups in private deployment storage.
Database files persist in `data/db`;
uploaded and generated images persist in `data/media`. Neither service exposes
ports on the host. HTTP requests retain the main site's HTTPS redirect.

Configure Gemini/Evolink keys in the administration settings before generating
images. Configure SMS and Alipay in the backend environment before enabling
those features. Back up the database and media together with the encryption
key before maintenance.

Passwords are stored as salted Argon2id hashes and cannot be displayed by the
administration UI. Existing Fernet and SHA256 accounts are upgraded after a
successful login. Keep the existing `PASSWORD_ENCRYPTION_KEY` during this
transition; changing it invalidates JWTs and prevents legacy Fernet logins.
Use `python database/migrate_passwords.py` to preview a bulk migration, then
`python database/migrate_passwords.py --apply` after taking a private backup.
SHA256 accounts require a successful login or a password reset to migrate.
Treat old database backups as sensitive: they may still contain reversible
passwords. No database has been modified by changing this repository.

Configure the real SMS provider credentials before using the SMS endpoints.
Outside development, disabled SMS causes these endpoints to fail explicitly.
In development, disabled SMS performs no delivery and never logs codes;
turn off registration SMS verification for local testing instead.

For existing Git history, `python scripts/sanitize_git_history.py` previews
identity and deployment-detail cleanup. `--apply` rewrites the current local
branch and saves a recovery bundle under `.git/privacy-backups/`. It also sets
the local commit identity to BoltPaint Contributors for future commits. Review
the rewritten history before replacing a published branch with an explicit
`--force-with-lease` push. Remote branches, existing clones and hosting caches
are separate copies; a local rewrite does not erase them. Reflogs, unreachable
objects and recovery bundles can retain old data locally. Publish Git refs or
a source archive, never a copy of the `.git` directory.

Run `python scripts/sanitize_git_history.py --check --ref HEAD` to verify the
current branch against the known identity, deployment-path and phone findings.
Omit `--ref HEAD` to also check local remote-tracking refs and reflogs. Output
contains only finding categories and locations; exit code 1 means findings
remain. This check does not replace a secret scanner or inspect remote caches.

Before replacing a published branch, commit and review the code fixes, inspect
`git ls-remote --heads --tags origin`, and record the reviewed remote commit.
Use an explicit lease on that commit when publishing the reviewed local history:

```sh
git push --force-with-lease=refs/heads/main:REVIEWED_REMOTE_COMMIT origin HEAD:refs/heads/main
```

Replace `REVIEWED_REMOTE_COMMIT` with the full commit hash you reviewed. If the
lease fails, inspect the new remote changes before proceeding. Other branches,
tags, collaborators' clones and hosting caches require separate review. Keep
recovery bundles and old database backups in private storage; the cleanup tool
never deletes them or performs a push automatically.

Generation and expansion logs must not contain prompts, account identifiers,
image URLs, provider bodies or exception text. Failure diagnostics contain only
a constant operation name, a random reference, an error category and an HTTP
status where available. The same reference appears in the public error or task
record for support. Gemini authentication uses the `x-goog-api-key` header,
following the [Gemini API reference](https://ai.google.dev/api), so keys stay out
of request URLs. Do not enable HTTP wire/header logging in production.
The application suppresses HTTPX/HTTPCore request-level diagnostics by default.
Prompt polishing now accepts `POST /generate/polish-prompt` with JSON
`{"prompt":"..."}` instead of a URL query, keeping prompts out of access logs.
Deploy the updated frontend and backend together; old query-only callers receive
422 and must migrate. Previously written logs and task error records require
separate private review; code changes do not erase existing stored content.

Run the privacy regression checks before publishing:

```sh
cd backend
python -m unittest discover -s tests
cd ..
node scripts/check_frontend_privacy.cjs
node --test scripts/tests/test_frontend_privacy.cjs
python -m unittest discover -s scripts/tests
gitleaks git --log-opts="HEAD" --redact=100 --ignore-gitleaks-allow
```

The backend checks need dependencies installed and a nonempty test-only
`PASSWORD_ENCRYPTION_KEY` in the test process environment; no production secret
or live database is needed. The frontend check needs `npm ci --prefix webApp`.
