# Tips & Tricks

This page provides helpful tips for using Scout services effectively.

## Analytics (Superset)

### Query Performance

- **Use partitioned columns**: Filter on the `year` column (derived from `message_dt`) for better query performance
- **Limit result sets**: Add `LIMIT` clauses to large queries during exploration
- **Leverage Delta Lake columnar format**: Select only the columns you need rather than `SELECT *`
- **Use SQL Lab for testing**: Test and refine queries in SQL Lab before creating visualizations

### Creating Dashboards

- **Start with the Scout Dashboard**: The pre-built Scout Dashboard provides a good template for creating custom dashboards
- **Use filters**: Add dashboard-level filters to make dashboards more interactive
- **Save queries as datasets**: Complex queries can be saved as virtual datasets for reuse across multiple charts

## Chat

### Getting Better Results

- **Be specific**: Include details like modality, date ranges, or specific fields in your questions
- **Use Scout terminology**: Reference field names from the [data schema](../reference/dataschema.md) for more accurate queries
- **Check the SQL**: Click **Explain Search** in the report viewer to verify the AI generated the correct query
- **Iterate**: Ask follow-up questions to refine results

### When to Use Chat vs. Analytics vs. Code

- **Use Chat for**: Quick exploratory questions, ad-hoc analysis, learning about the data, building and exporting a cohort
- **Use Analytics for**: Creating visualizations, building dashboards, sharing results with others
- **Use Code for**: Complex transformations, statistical analysis, machine learning, custom exports

(notebooks_ref)=
## Code (JupyterHub)

### Query Best Practices

- **Filter early**: Apply `WHERE` clauses as narrowly as possible so Trino's pushdown limits the scan
- **Partition on `year`**: All report tables partition by year — `WHERE year = 2024` prunes whole files, much faster than a `requested_dt` range
- **Use array functions**: Filter array columns with `any_match`:
  ```python
  pd.read_sql("""
      SELECT accession_number, diagnoses
      FROM reports_latest_epic_view
      WHERE any_match(diagnoses, x -> x.diagnosis_code = 'J18.9')
  """, engine)
  ```
- **Leverage convenience columns**: Use `resolved_epic_mrn` (or `resolved_mpi`) on the `_epic_view` views or dynamically-created ID columns instead of parsing `patient_ids` array

### Installing Additional Packages

The base Jupyter environment includes Trino client, pandas, matplotlib, seaborn, scikit-learn, statsmodels, pyarrow, and other core data analysis packages. For ML, NLP, or other specialized libraries, create a conda environment:

```bash
# Create an environment with specific packages
mamba create -n my-env python=3.11 ipykernel pytorch transformers scikit-learn -y

# Or use the sample environment file (in ~/Scout/environment.yml)
mamba env create -f ~/Scout/environment.yml
```

Environments are stored on your persistent home directory (`/home/jovyan/.conda/envs/`) and survive server restarts. The `nb_conda_kernels` extension automatically discovers them as Jupyter kernels -- after creating an environment, refresh the launcher to see it.

```{important}
Every environment you create must include `ipykernel` for `nb_conda_kernels` to discover it as a kernel. Without it, the environment won't appear in the Jupyter launcher.
```

```{note}
In air-gapped deployments, package requests are routed through a proxy transparently -- no extra configuration is needed.
```

### VS Code, Claude Code, and Codex

Your notebook server also runs VS Code in the browser (code-server), with the same
Python environment, Scout SDK, and home directory as JupyterLab, so `scout.query()` and
your notebooks work the same in both. Your server opens in VS Code unless you pick
**JupyterLab** under **Interface** on the server options page. You can also open
VS Code from the JupyterLab launcher and keep both open in separate tabs.

The **Terminal** option opens a full-window terminal instead. It runs in a tmux
session that keeps running if you close the tab, so you can reopen it and pick up
where you left off.

If your site runs XNAT, picking **Research** under **Data** gives your server an XNAT token
for your account in `XNAT_USER` and `XNAT_PASS`, so xnatpy connects without your password:
`xnat.connect(os.environ["XNAT_HOST"], user=os.environ["XNAT_USER"],
password=os.environ["XNAT_PASS"])`. The token stops working when your server stops.

If your site has set it up, the XNAT projects you can read are also mounted read-only
under `/data/projects`, and VS Code shows them next to your home directory. Open XNAT in
your browser once first, so it creates your account, then restart your server.

The Claude Code extension, the Claude Code CLI (`claude`), and the
[Codex CLI](https://github.com/openai/codex) (`codex`) are preinstalled. Point them at
an LLM gateway your organization provides. Their settings live in your home directory,
so they persist across server restarts.

**Adding your key.** Claude Code and Codex share one gateway key. When VS Code opens
and your key isn't set yet, it asks for it: click **Add Key** and paste the key. If you
choose **Later**, click **Add AI Gateway Key** in the status bar when you're ready. Until
the key is set, new terminals also print a reminder to run `scout-set-key`. To change it
later, run **Scout: Set AI Gateway Key** from the Command Palette, or run
`scout-set-key` in a terminal. Either saves the key to `~/.claude/settings.json` and
`~/.codex/auth.json`, and to any VS Code chat model in
`~/.local/share/code-server/User/chatLanguageModels.json` that holds the placeholder or
your previous key. Each file is readable only by you. Then reload the VS Code window and
open a new terminal.

If your site provides VS Code chat models, VS Code keeps them up to date each time it
starts and asks you to reload the window when they change. Chat models you add yourself
are kept, as long as their names differ from your site's.

**Claude Code.** Your settings live in `~/.claude/settings.json`. If your site sets up
a gateway, your server already points Claude Code at it, and you only need to add your
key. Otherwise, create the file with the gateway URL and your key:

```json
{
  "env": {
    "ANTHROPIC_BASE_URL": "https://llm-gateway.example.org/anthropic",
    "ANTHROPIC_AUTH_TOKEN": "your-key"
  }
}
```

**Codex.** Codex reads your key from the environment variable named by the gateway
provider's `env_key`, and new terminals set that variable from the key saved in
`~/.codex/auth.json`. If your site sets up a gateway, Codex already uses it, and you
only need to add your key. Otherwise, add the gateway as a provider in
`~/.codex/config.toml`:

```toml
model = "gpt-5.4-mini"
model_provider = "gateway"

[model_providers.gateway]
name = "LLM gateway"
base_url = "https://llm-gateway.example.org/v1"
env_key = "LLM_GATEWAY_KEY"
wire_api = "responses"
```

Then add your key with `scout-set-key` and open a new terminal.

To use another model the gateway serves, run `codex -m gpt-5.4`, or pick one with
`/model` inside Codex.

```{important}
Anything a coding agent reads, including query results, is sent to the model provider you
configure. Only use a provider your organization has approved for the data you work with.
```

### Working with Report Sections

The Delta Lake schema includes parsed report sections:
- `report_section_findings`
- `report_section_impression`
- `report_section_addendum`
- `report_section_technician_note`

Use these for targeted text analysis instead of parsing `report_text`.

### Saving Intermediate Results

When you start your server, **Server lifetime** sets how long it runs: 8 hours, 1 day or 2 days by default, though your site may offer other times. The server stops then, even if it is busy, and Scout sends you a notice before it does.

Your notebook files and home directory (`/home/jovyan/`) are kept, but in-memory variables are lost. To avoid potentially losing any important work, save notebooks frequently (Ctrl+S / Cmd+S) and save large DataFrames and intermediate results to disk.

**Pandas DataFrames:**
```python
# CSV (human-readable)
df.to_csv('/home/jovyan/checkpoints/results.csv', index=False)
df = pd.read_csv('/home/jovyan/checkpoints/results.csv')

# Parquet (faster, preserves types)
df.to_parquet('/home/jovyan/checkpoints/results.parquet')
df = pd.read_parquet('/home/jovyan/checkpoints/results.parquet')
```

**Python objects (pickle):**
```python
import pickle

# Save any Python object
with open('/home/jovyan/checkpoints/my_data.pkl', 'wb') as f:
    pickle.dump({'results': results, 'config': config}, f)

# Load it back
with open('/home/jovyan/checkpoints/my_data.pkl', 'rb') as f:
    data = pickle.load(f)
```

**ML models:**
```python
# scikit-learn
import joblib
joblib.dump(model, '/home/jovyan/models/classifier.joblib')
model = joblib.load('/home/jovyan/models/classifier.joblib')

# PyTorch
torch.save(model.state_dict(), '/home/jovyan/models/checkpoint.pth')
model.load_state_dict(torch.load('/home/jovyan/models/checkpoint.pth'))
```

## General Tips

### Keyboard Shortcuts

- **Superset SQL Lab**:
  - `Ctrl/Cmd + Enter`: Run query
  - `Ctrl/Cmd + Shift + Enter`: Run selected text

- **JupyterHub**:
  - `Shift + Enter`: Run cell and move to next
  - `Ctrl + Enter`: Run cell and stay
  - `Esc` then `A`: Insert cell above
  - `Esc` then `B`: Insert cell below

### Exporting Data

- **From Analytics**: Click Export in query results (CSV, Excel, etc.)
- **From Chat**: Use **Download CSV** in the report viewer for cohort searches, or take the SQL to Analytics/Code
- **From Code**: Use `df.to_csv()`, `df.to_parquet()`, or other pandas export methods on the result of `pd.read_sql(...)`

### Getting Help

- **Documentation**: Review the [data schema](../reference/dataschema.md), [architecture](../reference/architecture.md), and [ingestion](../operate/ingest.md) docs
- **Issue Tracking**: Report bugs or request features on [GitHub](https://github.com/washu-tag/scout/issues)
- **Admin Tools**: Contact your Scout administrator for access to Monitor, Orchestrator, or User Management interfaces
