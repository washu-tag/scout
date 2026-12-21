# Data Explorer

Browse XNAT projects, subjects, sessions and scans inside the Scout launchpad shell. The app is
called Data Explorer and served at `data-explorer.<domain>`; its chart, image, Keycloak client
and namespace use the `data-explorer` id too.

- `frontend/` is the UI: React 19 and TypeScript, built with Vite.
  `npm run build` writes it into `backend/data_explorer_app/static`, which the backend serves; the
  hashed bundles under `assets/` are cached for a year and the page itself on every load.
- `frontend/src/api.ts` gives the pages one `Api`: **live** (XNAT through the backend,
  `live.ts`), or **sample** (a synthetic site in the browser, `sample.ts` and the `sample*.ts`
  modules only it loads) on the dev server without a backend or in a build made with
  `VITE_SAMPLE_DATA=true`, which is how the sample-data artifact is built. Other builds leave the
  sample site out, and a failed `/api/me` shows the error with Reload. Pages never ask which
  side they run on; the `Api` and the user say what differs.
- `backend/data_explorer_app/` is a FastAPI app, one router per area under `routes/`: its own
  Keycloak sign-in, and reads that give the page what it shows of XNAT already shaped (a
  session's scans, files, thumbnails, snapshots and DICOM header, a project's people, the
  prearchive), all
  sending only the signed-in user's token for XNAT (`xnat-audience`, got by token exchange). The
  page has no general way to XNAT: every XNAT path the backend reads is on an allowlist. No service account. Its writes to XNAT, each as the signed-in user so XNAT
  decides who may: adding and removing project members, archiving or deleting a session in the
  prearchive, and setting a scan's quality.
  Downloads stream through the backend as attachments, so they need no separate XNAT sign-in.
  Links into XNAT's own pages show only to holders of the realm role `legacy-xnat` (the keycloak
  role's `keycloak_legacy_xnat_groups`): the app's fragment asks for the offered `legacy-xnat`
  client scope, the sign-in requests it, and the role arrives in the app's own access token.
  Sample mode shows them unless the address has `?legacy=0`.
  The image viewer reads a scan's DICOM files the same way and draws them with Cornerstone3D,
  loaded only when a viewer first draws one; it decodes compressed files with WebAssembly in a
  worker, which is all the page's CSP allows beyond its own scripts, styles and fonts (Geist is
  bundled). A SEG, RTSTRUCT or SR scan shows as its kind and DICOM file count instead of images;
  the scan it was drawn on is the session's scan whose series its header refers to, and is left
  unknown where the header can't be read or names none.
  The viewer takes a scan's images in the instance order XNAT recorded in the scan's catalog,
  or by file name where it recorded none, and once all have loaded puts them in slice order,
  unless a position holds more than one image.
  On a scan's page or in a worklist, the viewer fetches the image it opens on straight away, then
  the rest of a series of up to 1,000 images. XNAT parses a scan's whole catalog for each file it
  serves, so each image of a series costs it about in proportion to the series' length: in a
  longer series the viewer fetches only the images either side of the one shown, as many as keep
  the images fetched times the series' length at 1,000,000 (499 either side in a series of 1,001,
  50 in one of 10,000). On a session's page it shows XNAT's snapshot of the scan's middle image,
  which XNAT renders on the first request and keeps in the scan's SNAPSHOTS resource, and leaves
  the wheel to the page; it fetches the image shown once someone clicks the viewer, presses a key
  or uses its controls, and the rest once someone moves through the series.
  A text file of up to 1 MiB (a log, a container's output) also opens in the page as plain text,
  read through the same path checks.
- Each page reads only what it shows, from XNAT as the signed-in user (`search.py`,
  `views.py`). A project's sessions and Find are XNAT saved searches, one per session type the
  user can browse, merged in XNAT's order and paged; paging, sorting and facets re-use them,
  and a search XNAT has dropped (an hour after its last read) is built again. A session shared
  into a project carries that project's labels there. A session type XNAT fails to search is
  left out of a view, which names it as missing; so do a subject's sessions in Inactive projects
  and quick search. Downloads, worklists and the other checks look
  up only the sessions involved, at most 1,000 at a time; where a session isn't found and a type
  XNAT failed to search might hold it, they read it from XNAT's REST listing by ID, and fail only
  when that fails too. Text typed into a
  search is held to letters, digits, spaces and `. _ - / + : #`; an underscore matches any one
  character, as XNAT can't escape it. Project counts come from one search for the whole site,
  kept for five minutes, and each user sees only their own projects' counts. A project's own
  page counts from the newest read of the project's sessions search instead, so its header,
  overview and Sessions tab agree while sessions are being added.
- **Find** searches every session the user can open, once at least one filter is set. A
  request in plain words goes to the site's language model (an Ollama or OpenAI-style API),
  which only picks among the user's own projects and modalities, and returns ordinary facet
  filters; without a model, the backend reads requests by keyword matching, from the same
  projects and modalities. Each scan type typed
  in matches a scan's type (usually its series description), every word in the same scan, and
  a session matches any of them or, when the user picks All, all of them, in different scans
  or not. XNAT joins a session's scans once per search, so All searches each scan type alone,
  then searches the sessions found in every one by ID, up to 5,000 of them.
- Worklists made from Find results are kept in Postgres, in the database whose URL is in the
  Secret `database.secretName` names, which the app needs. Owners share a worklist
  with other Data Explorer users, assign or split its sessions, and change its task; readers take the
  next session (their own first, then unassigned, claimed so two readers never get the same one)
  and work it. A worklist stores session references only, and every read is narrowed to the
  sessions the reader's own XNAT access shows, so sharing a worklist never shares images. Each
  has a kind: **Scan QC** (pass or fail and a note per session, kept in the worklist and
  exported as CSV; a reader who may set a scan's quality in the session's project, an owner or
  member, also rates each scan, and every rating is set as the scan's quality in XNAT and kept in
  the worklist; a scan takes one rating at a time from any control, Scan QC's or the scan
  page's, while every control for it waits, also when the reader leaves and comes back, one XNAT
  refuses gives way to the scan's last rating XNAT took, and a verdict waits until every rating
  of the session is written and its scans are read), or **Annotate** (opens the session in XNAT Workstation and counts the SEG,
  RTSTRUCT and SR scans saved there).
  Sharing a worklist warns the owner of the worklist's projects whose people, read from XNAT as
  the owner, leave the new reader out (`GET /api/worklists/{id}/access/{user}`, up to 20 projects,
  public ones skipped), so they may not be able to open those sessions: in a project the owner
  owns it offers to add them, as a member for Scan QC or a collaborator for Annotate (an add
  leaves anyone already in the project as they are), and otherwise names the project's owners. Site-wide access doesn't show in a project's people,
  so the warning says "may".
- Downloads: up to about 2 GB, one zip that XNAT builds from a download catalog
  (`/xapi/archive/downloadwithsize`, then `/xapi/archive/download/{id}/zip`). Larger ones open a
  download tab (`/downloads/<id>`, outside the launchpad's frame, since browsers refuse a folder
  picker to a cross-origin frame): in Chrome or Edge it writes each file to a folder the user
  picks, with progress, retries, and a resume that asks to write to the same folder again (its
  handle is kept in the browser's IndexedDB) and skips files already saved; other browsers get
  zips of about 2 GB each. A download writes into a folder of its own, named with the end of
  its ID, which a resume keeps. Each session's files go in a folder named by its label (under its
  project and subject in that layout); sessions whose folders would share a name on disk each get
  their ID added (and a number where that name is taken too), and files whose names would be
  the same on disk, where case doesn't count, each get a number in a fixed order, so none
  overwrites or skips another's files and a resume finds the same names. Each download started from the download dialog is logged in the
  `downloads` table with the user and the sessions, and the browser reports how far it got; the
  Downloads page lists them, and a running download tab reports its progress to the app's other
  pages in the browser (BroadcastChannel) and holds a Web Lock while open, so they know it is
  alive even when the browser slows a hidden tab's timers. Links to a
  single scan's files aren't logged, so the table is the user's download history, not an audit
  trail. The download dialog checks every selected session up to 300; above
  that it takes the scan types and their counts from an XNAT search of every session's scans
  (`POST /api/sessions/scan-types`), sizes from 300 picked at random, and asks XNAT for the exact
  size. `downloads.show=false` hides every download option from the
  UI; the download routes stay, so it isn't access control.
- Projects marked inactive in XNAT appear together as one entry, **Inactive projects**, and each
  session keeps its own project for calls to XNAT. Subjects stay apart unless
  `inactiveProjects.mergeSubjectsByLabel=true`, for sites where the subject labels in those
  projects name the patient; then the backend merges them by label before paging.
- Asking to join a protected project leaves a request in Postgres, which the project's owners
  answer under People. With `notifications.enabled=true`, on a site with launchpad notices, the
  owners are also told in the launchpad bell (the project ID and the requester's name, never the
  note). Once one of them answers, the notice is withdrawn and the requester is told whether they
  were added. The owners are read from XNAT as
  the requester, which XNAT allows unless the site restricts user lists to administrators; there
  no notice is sent. Worklists send notices too: to someone a worklist is shared with, to someone
  sessions in it are assigned to (with how many they have to do), and to its owners once every
  session is done or skipped, never to the person who acted. Each names the worklist and links to
  it, and is withdrawn once it no longer holds (unshared, no longer an owner, nothing left
  assigned to them, a session reopened or added once all were done, the worklist deleted).
- `helm/data-explorer` installs the app with a Keycloak realm fragment, a launchpad catalog chip (Apps
  menu) and a deep-link ingress.

## Develop

    uv sync
    uv run ruff check .
    uv run pytest      # worklist tests also need a scratch Postgres:
    docker run -d --rm --name data-explorer-test-pg -e POSTGRES_PASSWORD=test -e POSTGRES_DB=data_explorer \
      -p 127.0.0.1:55432:5432 postgres:16-alpine
    DATA_EXPLORER_TEST_DATABASE_URL=postgresql://postgres:test@127.0.0.1:55432/data_explorer uv run pytest

    cd frontend
    npm ci
    npm run dev        # sample data at http://127.0.0.1:5173 while no backend answers
    npm run lint && npm test && npm run build
    VITE_SAMPLE_DATA=true npm run build   # the sample-data artifact

`npm test` also runs `e2e/viewer.test.ts`: it builds a small page around the image viewer and opens
synthetic DICOM files (`e2e/public`: single-frame, multiframe and JPEG Baseline, made by
`uv run e2e/make-fixtures.py`) in Playwright's Chromium (`npx playwright-core install chromium`),
under the app's CSP.

Scout's CI (`.github/workflows/ci.yaml`) runs the backend tests and the frontend lint, tests and
build, and pre-commit formats both.

## Deploy

Ansible deploys the app when `enable_data_explorer` is true, with `make install-data-explorer` or
as part of `make all`; see `ansible/roles/data_explorer/README.md`.

## Remove

Set `enable_data_explorer` to false, then:

    helm uninstall data-explorer -n data-explorer
    kubectl delete namespace data-explorer

The client secret is kept on uninstall (`helm.sh/resource-policy: keep`) until the namespace goes.
