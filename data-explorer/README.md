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
  session's scans, files, thumbnails and DICOM header, a project's people, the prearchive), all
  sending only the signed-in user's token for XNAT (`xnat-audience`, got by token exchange). The
  page has no general way to XNAT: every XNAT path the backend reads is on an allowlist. No service account. Its writes to XNAT, each as the signed-in user so XNAT
  decides who may: launching Container Service commands (off unless `processing.launch=true`),
  adding and removing project members, archiving or deleting a session in the prearchive, and
  setting a scan's quality.
  Downloads stream through the backend as attachments, so they need no separate XNAT sign-in.
  Links into XNAT's own pages show only to holders of the realm role `legacy-xnat` (the keycloak
  role's `keycloak_legacy_xnat_groups`): the app's fragment asks for the offered `legacy-xnat`
  client scope, the sign-in requests it, and the role arrives in the app's own access token.
  Sample mode shows them unless the address has `?legacy=0`.
  The image viewer reads a scan's DICOM files the same way and draws them with Cornerstone3D,
  loaded only when a viewer first shows; it decodes compressed files with WebAssembly in a
  worker, which is all the page's CSP allows beyond its own scripts, styles and fonts (Geist is
  bundled). A SEG, RTSTRUCT or SR scan shows as its kind and DICOM file count instead of images;
  the scan it was drawn on is the session's scan whose series its header refers to, and is left
  unknown where the header can't be read or names none.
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
  kept for five minutes, and each user sees only their own projects' counts.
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
  of the session is written and its scans are read), **Annotate** (opens the session in XNAT Workstation and counts the SEG,
  RTSTRUCT and SR scans saved there), or **Process** (an XNAT Container Service command run on every session, below).
- **Processing** runs XNAT Container Service commands as the signed-in user. Run status is read
  from the containers XNAT shows the user, each with who launched it: their own, and everyone's in
  projects they own. A launch from a worklist is one request to the backend, which checks the
  launcher is a member and can open each session, launches the worklist's command (holding the
  worklist's launch lock meanwhile, so its command, inputs and choice of scans can't change and no
  second launch from it
  starts until XNAT answers) and records on each session who launched
  it, with the bulk launch XNAT ran it in, or XNAT's reason when it took no run for it. One rule says when a
  launch is done, used by the worklist, the session's Runs tab and the Runs page (`settle` in
  `runmodel.ts`): it is going while any of its targets is going or an expected target (the scans
  or session the launch took) has no workflow in XNAT yet, and settled once every expected target
  has a final run, ended without one, or was refused. Its targets come from
  `/api/process/launches`, asked only about launches not settled yet, at most 200 a request; a
  read that fails is said, with a way to try again. A target XNAT gave up on before a run shows as not
  started beside the ones still going; once settled, a session with one did not start, with
  XNAT's reason, and is offered for a rerun. Once settled, an item shows how the runs of its own
  launch ended, picked by launch ID, never a later run of another launch. A member sees another
  member's launch as starting until it settles, then as its runs ended, read from its targets
  where XNAT hides the runs.
  While waiting on XNAT a page asks about its launches not settled yet every 3 seconds for 2
  minutes, then every 30, and never while its last read is still out; only the latest read, after the launches asked change or are cleared, is kept or ends that wait; it reads the runs
  themselves every 8 seconds while a run or launch is going, else every minute. Each run carries the backend's reading of its status, going or over and how it
  ended, and a status it doesn't know counts as going. Container Service starts runs from a
  queue, and one that fails before it starts (staging) leaves no container, only its XNAT
  workflow, failed, with the reason in its details and the launch ID as its job ID. The backend
  reads a launch's targets from those workflows (`/api/process/launches`): one call per launch to
  the batch launch plugin's listing, filtered by that launch's `jobId`, as the user, read back to
  a day before the launch where the page knows when it was made (a worklist item's launch, or one
  made in that tab), else over the last 90 days; each target with its session, status and
  whether its container was made; a target
  that ended without a container did not start, with that reason. The same listing for the same
  user is answered from memory for a few seconds, so several tabs asking at once make one call.
  Commands come from asking XNAT what runs on each session type and
  on each scan type, since XNAT lists a command made for scans only for a scan type (and its
  children); a site can limit them with `processing.commands`, a list of Container Service
  wrapper or command names.
  Container Service's own per-project on/off switch doesn't apply here: 3.9 never checks it at
  launch, only for XNAT's own menus. The scan types are those the scans of up to 20 of the chosen
  sessions hold, at most 10 per project; where none of a project's sessions could be read, the
  type that goes with the session type (`xnat:mrScanData` for `xnat:mrSessionData`). A type XNAT
  doesn't know counts as having no commands. A launch sends only the scans whose type XNAT lists
  the command for, asking once per type and at most 40 types a launch, and says how many it left
  out. A scan command runs once per scan, on every scan of each session or on those whose type or
  series description holds one of the words the owner keeps on the worklist; rerunning one runs
  only the scans whose last run failed or that did not start, and a session with none left to
  rerun (a later launch redid them) is left out rather than rerun on every scan. A processing worklist reads
  its runs project by project; a project XNAT fails to list is named, read again every 10
  seconds (8 while a run or launch is going), and its sessions aren't offered a launch until it lists them again. A worklist keeps,
  for each session, the scans its latest launch took and those XNAT refused. Scans whose
  IDs hold spaces or commas are left out. A
  worklist runs its command on the sessions not run yet, reruns the ones that failed, were
  cancelled or did not start, and, with a caution that it adds output, runs the complete ones
  again, as it does, with a caution that XNAT hasn't started them, the ones still going whose
  target has no workflow in XNAT yet (not one queued in Container Service, or another member's run
  the reader can't see; the reader decides, nothing waits on a clock). For a scan command that
  starts only the scans the launch took with no workflow yet, and only once the runs of that
  launch name the scan of each workflow it has, since XNAT's workflow listing doesn't name a
  scan; until a queued workflow has its run, nothing is offered, nor is a scan or session that a run of a launch neither listing names is on, since that run may be the target. The scans a rerun or a start
  again runs on are fixed when its run sheet opens, and a sheet left with none of a session's
  scans offers no run, never every scan. A launch sends every target to the backend in one
  request, up to 1,000 sessions, its scans grouped by session (one too large for the 1 MiB
  request body is refused, and the run sheet says so), and the backend asks XNAT for one bulk
  launch per project with all of that project's sessions or scans. The Run menu on a
  session's page and on a selection lists the commands last launched in the project and those for
  the sessions, each opening one run sheet that also lists every command with a search. Sessions
  in projects where the user is a collaborator are skipped, since Container Service accepts their
  launch but never starts it. A session's Runs tab lists every run on the session that XNAT shows
  the user, of any command and launcher, newest first; the run picked shows its log, its inputs
  and history, cancel and Run again, which starts from the inputs the run ran with where XNAT
  shows them. A launch from the page shows there at once, as starting, until it settles; targets
  XNAT refused, or gave up on before a run, say why. Once the
  Runs tab has been shown, the session's runs stay watched on every tab, and when one of them
  ends the page reads its scans, files and derived data again; the browser
  keeps those, a project's people and the prearchive for 30 seconds.
  Runs are named from `/xapi/commands/{id}`, with the wrapper's name added where two of a
  command's wrappers share a label, and dated by the first entry of their history, which Container
  Service writes when it makes the run. The Runs page (`/runs`, always in the top bar) lists the
  user's runs of the last 90 days, or everyone's in the projects they can read, in every project.
  It needs the batch launch plugin with `jobId` in its workflow listing: one `POST /xapi/workflows`
  lists the user's Container Service workflows of the last 90 days (or everyone's they may see)
  in every project (the newest 5,000; the page says when older ones are left out), each with its
  project and its bulk launch (`jobId`), then `/xapi/projects/{p}/containers` is read only in the
  projects those name, keeping the runs of those workflows; it never uses Container Service's
  site-wide listings. The backend reads at most six of these workflow and run listings from XNAT
  at once, over every request, the notice check's included. Without the plugin the page says so, and session and project runs still
  show. Runs are grouped by launch. Each launch made from Data Explorer (a Run, a worklist launch
  or a rerun) is kept in Postgres (`launches`) with the projects it goes to, written before the
  first bulk launch goes out, then each project's bulk launch ID and how many targets XNAT took
  in it as XNAT answers (none where XNAT refused the project), who made it and when; a project
  the request didn't hear from is settled as taking nothing when the request ends, or as the app
  starts. It shows as one row listing its projects. A launch made elsewhere, as in XNAT's
  own pages, shows one row per bulk launch, by the job ID Container Service gives every run of
  one bulk launch in a project (a project's or session's runs read it from the plugin's listing
  of that project's workflows of the last 90 days); a run without one is a launch of its own.
  Rows come from the launches' workflows as well as their runs, so a launch whose targets all
  ended before a run still shows. Each target has one state: its run's where XNAT shows one,
  else its workflow's, and its workflow's too where the run was read going but the workflow has
  since ended (a workflow ends a few seconds after its run, as it finalizes); one that ended
  without a run did not start. A launch's targets on a session are resolved once into records
  of that state, one per workflow or run XNAT shows, however often its listings repeat one (its workflow and run listings may be read
  at different moments, so a run whose workflow a read missed is still a target, and a run takes the launch of the workflow it names where its own listing missed it), with one for
  each target it expected that has neither yet and each XNAT refused, and everything reads them or the runs as they stand: a worklist item's state (its
  going run, else the worst way its targets ended, so a target known only by its workflow
  counts), the run tables, waits and polling, and which scans a rerun, a start again or a cancel
  takes, on a worklist, a session's Runs tab and the Runs page, where that state also settles a
  launch and gives a row's progress and its Running and Failed filters; a launch from Data Explorer also counts the targets XNAT took that aren't listed
  yet as starting, and is going while one of its projects is still to answer, from what the
  server keeps of it, whichever tab made it, shown only for the projects the reader can read
  (all of them to its launcher). A launch the address names is read whole by its launch ID, with
  what it expects found by that ID too, so it waits for targets XNAT took before any workflow is
  listed, and so are the other bulk launches the reader can read of the launch from Data
  Explorer it was made in, which its row waits on too, whether the listing has them or not; its row, its filters and the wait on it all read one settlement of it, from that read
  where there is one, else from the listing. Once a named launch settles, the runs are listed again at once, after
  any listing still out, and the Runs page lists them every 8 seconds while any launch, as its
  records stand, is going, else every minute. The launch picked shows its runs and its targets that did not start, with
  XNAT's reason, cancels its running ones and
  reruns its failed or cancelled ones, leaving out any session or scan a later run of the command
  is going on or finished. A launch from a selection clears the selection once it is sent, as a
  download does. A launch from a selection, or a rerun from the Runs page, opens the
  Runs page on exactly that launch, by the bulk launch IDs XNAT answered it with (one per project,
  `/runs?launch=...`, as a notice's link names one); it waits while one of them is not settled,
  judged by what each launch made in that tab expected, else by the targets XNAT made, and names
  the targets that did not start with XNAT's reason; a launch made elsewhere that XNAT has no
  workflow of once read says no runs were found and isn't waited for, until the listing of runs
  shows one of its workflows. A
  project's owners have a Processing tab listing the commands for its latest 20 sessions, what
  each runs on (its wrapper's contexts, from `/xapi/commands/{id}`) and when it last ran
  there, where they set the project's defaults for a
  command's inputs (`/xapi/projects/{p}/wrappers/{id}/config`). Container Service keeps one
  configuration per project and replaces it whole, so the page writes back the one it read with
  only those defaults changed, as XNAT's own settings page does, and with `enable=false`, which
  leaves the project's on/off switch as it is. XNAT refuses anyone but the project's owners.
  Before a launch the page reads the command's inputs from Container Service's bulk launcher for
  one of the sessions and shows the ones a user may set, with that project's defaults. Values that
  differ from the defaults go with every run, and owners' changes are kept on the worklist for the
  next launch; a worklist launch takes the values kept on the worklist and only a typed password
  from the launcher, and runs only on scans the worklist's choice of scans takes: the backend reads
  the sessions' scans with one search per session type, as the download dialog does, and answers
  the others as refused, with why, rather than refusing the
  launch, and a rerun offers only scans the worklist's words take. A password's value is never read back or kept, and a value Container Service would
  refuse (`;`, `&&`, `||`, a backtick or `(`) is refused before the launch. Launching is a
  same-origin JSON POST, sent with the user's token, off unless `processing.launch=true`, and it
  needs the batch launch plugin with `jobId` in its workflow listing: `/api/me` says `canLaunch`
  only where a probe of that listing answers filtered by `jobId` (kept for ten minutes once XNAT
  says either way, not after a passing failure), and
  without it Run is hidden as when launching is off. Opening
  a run shows its stdout or stderr from Container Service's `logSince`, which reads a live run's
  log and, once the run is over, the saved file; a live run's log is followed every few seconds
  from where the last read ended, and read again, each time after longer, when a read fails. A run on the Kubernetes backend has one log, stdout and stderr
  together, which Container Service gives as stdout, so the page shows that log alone. A log over
  1 MiB is offered as a link to XNAT instead, to `legacy-xnat` holders, and of a log it follows
  the page keeps the last 1 MiB. Container Service lets a run's launcher, the project's owners and
  site data admins read its log; anyone else is told so. A running run can be cancelled, one at a
  time or every running run in a worklist, after a confirmation
  (`/xapi/projects/{p}/containers/{id}/kill`, also off unless
  `processing.launch=true`); Container Service allows it to the launcher, the project's owners and
  site data admins and answers anyone else 401. A cancelled run shows as Cancelled and is rerun
  with the failed ones: Container Service marks it `Failed (Killed)`, and when the Kubernetes
  backend then reports it `Failed`, the `kill` in its history still names it cancelled. A session
  lists every run on it, not only the latest, and an opened run shows who launched it, its image,
  exit code, inputs, outputs and status history from `/xapi/containers/{id}`. The backend picks
  those fields one by one: the environment (`XNAT_USER` with the alias token, `XNAT_PASS`, which
  Container Service shows as `******`), mounts, command line, labels and secrets are never passed
  on, nor an input marked sensitive (shown as `*****`) or the raw values sent at launch. To anyone
  but the launcher and the project's owners Container Service redacts all of it but the status,
  and the page says so.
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
  no notice is sent.
- With notices on, the app tells a user in the bell when every run of one of their launches has
  ended, how many completed, failed or were cancelled, linking to the launch on the Runs page:
  one notice for each launch from Data Explorer once each bulk launch in it lists a workflow for
  every target XNAT took and all of them have ended (naming
  how many projects when there are several), and one for each bulk launch made elsewhere.
  The notice names the command and counts each run's ending as the Runs page does, from the
  project's runs; a workflow without a run there counts by its own status. Where XNAT fails to
  list the project's runs or to name the command, the notice waits for a later check and counts
  as unsent, not as going.
  These notices are sent only while Data Explorer is open in one of the user's browser tabs, and
  need the batch launch plugin with `jobId` in its workflow listing; without the plugin the server
  answers that nothing is going or unsent, so the browser stops asking. The browser asks: once
  when the app opens, then every 45 seconds while one of the user's launches is going or one was
  just launched, so a launch is told of within one check of its end however long it ran. The server finds the user's launches
  of the last 7 days from the plugin's listing of their workflows, and those from Data Explorer
  from Postgres too, so one whose workflows aren't made yet counts as going (one in which XNAT
  took no target is never told of), reads each one that looks ended
  and wasn't told of yet whole from the plugin's listing of its `jobId` (so one begun earlier, or
  cut from the listing, counts every target), and records each launch it told them of in Postgres
  (`run_notices`), so several tabs tell them once; a notice that failed, or one a stopped
  server claimed but never sent, is sent again later, and the browser keeps asking; with no
  launch going, each time after twice the wait while the same number stay unsent. One the
  launchpad refuses (4xx)
  three times is given up and logged once. A launch that ends while the app is closed
  is told of the next time it opens; a user's first check ever records as told, without a
  notice, the launches it found ended once each was read whole.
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
