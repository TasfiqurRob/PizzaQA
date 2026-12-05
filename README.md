# PizzaBurg Quality Control

PizzaBurg Quality Control is a local web app for inspecting restaurant products from photos and tracking quality by product and branch. OpenAI vision estimates visible attributes such as topping counts and coverage. A Python scoring engine applies the product's saved rubric to produce a score out of 100, a grade, and correction notes.

**Stack:** Python, FastAPI, Uvicorn, OpenAI Responses API, Pillow, SQLite, HTML, CSS, and vanilla JavaScript.

## Features

- **Photo inspections.** Upload or drag in an image, choose Eco or High Accuracy, and review measurements, model confidence, and any automatic-failure reasons.
- **Product standards.** Define weighted checks for counts, percentages, sector coverage, and visual quality. Review proposed ranges from up to 20 approved reference photos before applying them.
- **Duplicate detection and regrading.** SHA-256 identifies an exact photo already inspected for the same product. Reuse the saved result without an API call, or regrade and keep both records.
- **History and dashboard.** Filter history by product and branch, attach optional order numbers, and compare inspection counts, average scores, and pass rates. Each result retains a snapshot of the rubric used.
- **Protected deletion.** Separate server-side codes protect inspection and product deletion. Deleting a product also removes its inspections and reference photos. Shared inspection images are retained while any remaining record uses them.
- **Session restoration.** The browser remembers the last result, selected page, form fields, and history filters.

## Quick start

You need Python 3.11 or newer and an OpenAI API key with access to the models configured in `config.py`. Run these commands from the folder containing `app.py`.

**Windows (PowerShell)**

```powershell
python -m pip install -r requirements.txt
Copy-Item .env.example .env
```

**macOS or Linux**

```bash
python3 -m pip install -r requirements.txt
cp -n .env.example .env
```

Open `.env` and paste your API key after `OPENAI_API_KEY=`. If you already have a `.env` file, edit it directly and skip the copy step. Git ignores `.env`. The public template is [`.env.example`](.env.example).

Start the app with `run_windows.bat` on Windows or `bash run_mac_linux.sh` on macOS or Linux. Open [http://127.0.0.1:8000](http://127.0.0.1:8000). FastAPI's interactive API reference is available at [http://127.0.0.1:8000/docs](http://127.0.0.1:8000/docs).

## Configuration

| Setting | Where to set it | Purpose |
| --- | --- | --- |
| `OPENAI_API_KEY` | `.env` or environment | Enables photo inspections and reference-photo analysis. |
| `ECO_MODEL`, `HIGH_ACCURACY_MODEL` | `config.py` | Selects the model for each inspection mode. |
| `PIZZABURG_DELETE_CODE` | `.env` or environment | Overrides the local inspection deletion code. |
| `PIZZABURG_PRODUCT_DELETE_CODE` | `.env` or environment | Overrides the local product deletion code. |

Process environment variables take precedence over `.env`. Restart the app after changing configuration.

## How to use it

1. In **Inspect**, pick a product and optionally select a branch and enter an order number. The branch dropdown starts with Mirpur, Banasree, Khilgaon, and Dhanmondi.
2. Upload a photo, select an inspection mode, and click **Inspect product**. Review the score, per-metric results, and improvement notes.
3. Use **History** to revisit an inspection or **Dashboard** to review aggregate results.
4. Use **Products & Standards** to manage products and scoring rubrics. For calibration, upload approved reference photos, click **Analyze ideal photos**, review the suggestions, then click **Apply suggestions**.

Visual measurements are estimates. Use them alongside known recipe standards and human quality-control review.

## Data and deployment

| Location | Contents |
| --- | --- |
| `data/pizzaburg_qa.sqlite3` | Products, rubrics, scores, inspection details, and rubric snapshots |
| `data/uploads/` | Inspection images |
| `data/references/` | Calibration photos organized by product |
| Browser `localStorage` | UI preferences and the last viewed result ID |

Back up the entire `data/` folder while the server is stopped to retain the database and its images. Inspection and calibration photos are sent to the configured OpenAI model for analysis.

This repository runs as a single local installation with SQLite and filesystem storage. A public or shared deployment would need authentication and appropriate access controls. Keep real inspection data and API credentials out of public repositories.
