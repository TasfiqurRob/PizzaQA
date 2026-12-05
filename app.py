import base64
import hashlib
import io
import json
import math
import os
import secrets
import shutil
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from openai import OpenAI
from PIL import Image

from config import OPENAI_API_KEY, ECO_MODEL, HIGH_ACCURACY_MODEL

APP_DIR = Path(__file__).resolve().parent
STATIC_DIR = APP_DIR / "static"
DATA_DIR = APP_DIR / "data"
UPLOAD_DIR = DATA_DIR / "uploads"
REFERENCE_DIR = DATA_DIR / "references"
DB_PATH = DATA_DIR / "pizzaburg_qa.sqlite3"
DELETE_CODE = os.getenv("PIZZABURG_DELETE_CODE", "MIRBRO")
PRODUCT_DELETE_CODE = os.getenv("PIZZABURG_PRODUCT_DELETE_CODE", "BEGONE")

for p in (DATA_DIR, UPLOAD_DIR, REFERENCE_DIR):
    p.mkdir(parents=True, exist_ok=True)

app = FastAPI(title="PizzaBurg Quality Control", version="6.0")
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def db() -> sqlite3.Connection:
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    return con


def default_rubric() -> list[dict[str, Any]]:
    return [
        {
            "key": "sausage_coverage_percent",
            "label": "Sausage / meat coverage",
            "type": "percent",
            "ideal_min": 35,
            "ideal_max": 45,
            "acceptable_min": 30,
            "acceptable_max": 50,
            "weight": 25,
            "unit": "%",
            "instruction": "Estimate the percentage of the non-crust pizza area visibly covered by sausage/meat strips. This is 2D visible surface coverage, not weight.",
        },
        {
            "key": "meat_distribution_sectors",
            "label": "Meat distribution",
            "type": "sectors",
            "ideal_min": 8,
            "ideal_max": 8,
            "acceptable_min": 6,
            "acceptable_max": 8,
            "weight": 15,
            "unit": "/8 sectors",
            "instruction": "Mentally divide the pizza into 8 equal angular sectors and count how many have a reasonable amount of sausage/meat.",
        },
        {
            "key": "green_pepper_count",
            "label": "Green pepper",
            "type": "count",
            "ideal_min": 17,
            "ideal_max": 22,
            "acceptable_min": 15,
            "acceptable_max": 24,
            "weight": 10,
            "unit": "pieces",
            "instruction": "Count distinct visible green capsicum/bell-pepper chunks. Do not count tiny green specks.",
        },
        {
            "key": "red_chilli_count",
            "label": "Red chilli",
            "type": "count",
            "ideal_min": 9,
            "ideal_max": 15,
            "acceptable_min": 7,
            "acceptable_max": 17,
            "weight": 10,
            "unit": "pieces",
            "instruction": "Count distinct visible red chilli slices/pieces used as garnish. Do not count sauce streaks.",
        },
        {
            "key": "onion_arc_count",
            "label": "Onion arcs",
            "type": "count",
            "ideal_min": 14,
            "ideal_max": 18,
            "acceptable_min": 12,
            "acceptable_max": 20,
            "weight": 10,
            "unit": "arcs",
            "instruction": "Count distinct intentional onion arcs/rings. Do not count tiny broken fragments separately when they clearly belong to one arc.",
        },
        {
            "key": "non_crust_percent",
            "label": "Non-crust / topped area",
            "type": "percent",
            "ideal_min": 82,
            "ideal_max": 88,
            "acceptable_min": 79,
            "acceptable_max": 90,
            "weight": 10,
            "unit": "%",
            "instruction": "Estimate the inner topped/non-crust area as a percentage of total pizza area inside the outer edge.",
        },
        {
            "key": "visible_cheese_percent",
            "label": "Visible cheese / base",
            "type": "percent",
            "ideal_min": 35,
            "ideal_max": 50,
            "acceptable_min": 30,
            "acceptable_max": 55,
            "weight": 10,
            "unit": "%",
            "instruction": "Estimate the percentage of non-crust area where melted cheese/light base is visibly exposed between toppings.",
        },
        {
            "key": "crust_doneness",
            "label": "Crust doneness",
            "type": "quality",
            "weight": 5,
            "criteria": "Crust should be evenly golden / orange-brown and properly baked, without severe pale or burnt sections.",
        },
        {
            "key": "pizza_shape",
            "label": "Pizza shape",
            "type": "quality",
            "weight": 5,
            "criteria": "Pizza should be near circular with no significant deformation or major uneven rim.",
        },
    ]


def init_db() -> None:
    with db() as con:
        con.executescript(
            """
            CREATE TABLE IF NOT EXISTS products (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                category TEXT NOT NULL DEFAULT 'Pizza',
                size TEXT NOT NULL DEFAULT 'Large',
                description TEXT NOT NULL DEFAULT '',
                rubric_json TEXT NOT NULL,
                active INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS inspections (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                image_hash TEXT NOT NULL,
                product_id INTEGER NOT NULL,
                branch TEXT NOT NULL DEFAULT '',
                order_number TEXT NOT NULL DEFAULT '',
                mode TEXT NOT NULL,
                model TEXT NOT NULL,
                score REAL,
                grade TEXT,
                confidence INTEGER,
                image_path TEXT NOT NULL,
                measurements_json TEXT NOT NULL,
                rows_json TEXT NOT NULL,
                inspector_note TEXT NOT NULL DEFAULT '',
                auto_fail_json TEXT NOT NULL DEFAULT '[]',
                usage_json TEXT,
                rubric_snapshot_json TEXT NOT NULL,
                previous_inspection_id INTEGER,
                created_at TEXT NOT NULL,
                FOREIGN KEY(product_id) REFERENCES products(id),
                FOREIGN KEY(previous_inspection_id) REFERENCES inspections(id)
            );
            CREATE INDEX IF NOT EXISTS idx_inspections_hash_product ON inspections(image_hash, product_id, created_at DESC);
            CREATE INDEX IF NOT EXISTS idx_inspections_product ON inspections(product_id, created_at DESC);
            """
        )
        existing = con.execute("SELECT COUNT(*) c FROM products").fetchone()["c"]
        if existing == 0:
            now = utc_now()
            con.execute(
                "INSERT INTO products(name, category, size, description, rubric_json, created_at, updated_at) VALUES(?,?,?,?,?,?,?)",
                (
                    "BBQ Meat Machine",
                    "Pizza",
                    "Large",
                    "PizzaBurg Large BBQ Meat Machine visual QA standard.",
                    json.dumps(default_rubric()),
                    now,
                    now,
                ),
            )


init_db()


def row_to_product(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "name": row["name"],
        "category": row["category"],
        "size": row["size"],
        "description": row["description"],
        "active": bool(row["active"]),
        "rubric": json.loads(row["rubric_json"]),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def get_product(product_id: int) -> dict[str, Any]:
    with db() as con:
        row = con.execute("SELECT * FROM products WHERE id=?", (product_id,)).fetchone()
    if not row:
        raise HTTPException(404, "Product not found")
    return row_to_product(row)


def safe_key(text: str) -> str:
    out = "".join(ch.lower() if ch.isalnum() else "_" for ch in text.strip())
    out = "_".join(filter(None, out.split("_")))
    if not out:
        out = "metric"
    if out[0].isdigit():
        out = "m_" + out
    return out[:60]


def validate_rubric(rubric: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not isinstance(rubric, list) or not rubric:
        raise HTTPException(400, "Rubric must contain at least one metric")
    seen = set()
    total_weight = 0.0
    clean = []
    for i, raw in enumerate(rubric):
        t = raw.get("type")
        if t not in {"count", "percent", "sectors", "quality"}:
            raise HTTPException(400, f"Unsupported metric type at row {i+1}")
        label = str(raw.get("label", "")).strip()
        if not label:
            raise HTTPException(400, f"Metric {i+1} needs a label")
        key = safe_key(str(raw.get("key") or label))
        if key in seen:
            raise HTTPException(400, f"Duplicate metric key: {key}")
        seen.add(key)
        weight = float(raw.get("weight", 0))
        if weight <= 0:
            raise HTTPException(400, f"{label}: weight must be greater than zero")
        total_weight += weight
        item = {
            "key": key,
            "label": label,
            "type": t,
            "weight": weight,
        }
        if t == "quality":
            item["criteria"] = str(raw.get("criteria", "")).strip() or f"{label} should meet the approved PizzaBurg standard."
        else:
            try:
                ideal_min = float(raw["ideal_min"])
                ideal_max = float(raw["ideal_max"])
                acceptable_min = float(raw.get("acceptable_min", ideal_min))
                acceptable_max = float(raw.get("acceptable_max", ideal_max))
            except Exception:
                raise HTTPException(400, f"{label}: numeric ranges are incomplete")
            if not (acceptable_min <= ideal_min <= ideal_max <= acceptable_max):
                raise HTTPException(400, f"{label}: ranges must satisfy acceptable min ≤ ideal min ≤ ideal max ≤ acceptable max")
            item.update(
                ideal_min=ideal_min,
                ideal_max=ideal_max,
                acceptable_min=acceptable_min,
                acceptable_max=acceptable_max,
                unit=str(raw.get("unit", "")).strip(),
                instruction=str(raw.get("instruction", "")).strip() or f"Measure {label} from the visible product.",
            )
        clean.append(item)
    if total_weight <= 0:
        raise HTTPException(400, "Total rubric weight must be greater than zero")
    return clean


def encode_image(raw_bytes: bytes, max_side: int, quality: int = 80) -> str:
    image = Image.open(io.BytesIO(raw_bytes)).convert("RGB")
    image.thumbnail((max_side, max_side))
    out = io.BytesIO()
    image.save(out, format="JPEG", quality=quality, optimize=True)
    return "data:image/jpeg;base64," + base64.b64encode(out.getvalue()).decode("utf-8")


def image_hash(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def save_image(raw: bytes, digest: str) -> str:
    path = UPLOAD_DIR / f"{digest}.jpg"
    if not path.exists():
        try:
            image = Image.open(io.BytesIO(raw)).convert("RGB")
            image.thumbnail((1800, 1800))
            image.save(path, "JPEG", quality=88, optimize=True)
        except Exception:
            path.write_bytes(raw)
    return str(path.relative_to(APP_DIR))


def schema_for_rubric(rubric: list[dict[str, Any]]) -> dict[str, Any]:
    props: dict[str, Any] = {
        "image_valid": {"type": "boolean"},
        "confidence": {"type": "integer", "minimum": 0, "maximum": 100},
        "major_visual_issue": {"type": "boolean"},
        "observation": {"type": "string"},
    }
    required = list(props.keys())
    for metric in rubric:
        key = metric["key"]
        if metric["type"] in {"count", "sectors"}:
            props[key] = {"type": "integer", "minimum": 0, "maximum": 1000}
        elif metric["type"] == "percent":
            props[key] = {"type": "number", "minimum": 0, "maximum": 100}
        else:
            props[key] = {"type": "string", "enum": ["pass", "minor", "fail"]}
        required.append(key)
    return {"type": "object", "properties": props, "required": required, "additionalProperties": False}


def inspection_prompt(product: dict[str, Any]) -> str:
    lines = [
        "You are a strict restaurant visual QA measurement system for PizzaBurg.",
        f"Product: {product['size']} {product['name']} ({product['category']}).",
        "Analyze ONLY the submitted product image. Extract measurements; do not calculate a final score.",
        "The rubric below is authoritative. Use it only to understand what to measure, not to bias a measurement toward the target.",
        "Photo rules: ignore board, table, background, rotation, mild perspective, mild shadows, and ordinary lighting variation. Judge the food itself.",
        "If the product cannot be reliably inspected because it is cropped, obscured, extremely blurry, or clearly a different product, set image_valid=false.",
        "For quality metrics return pass, minor, or fail based on the supplied criterion.",
        "METRICS:",
    ]
    for m in product["rubric"]:
        if m["type"] == "quality":
            lines.append(f"- {m['key']} ({m['label']}): QUALITY. Criterion: {m['criteria']}")
        else:
            lines.append(
                f"- {m['key']} ({m['label']}): {m['type'].upper()}. {m['instruction']} "
                f"Approved ideal {m['ideal_min']:g}–{m['ideal_max']:g}{(' '+m['unit']) if m.get('unit') else ''}."
            )
    lines.append("major_visual_issue=true only for a severe obvious defect that would independently justify human review or failure.")
    return "\n".join(lines)


def reference_prompt(product: dict[str, Any]) -> str:
    lines = [
        "You are measuring APPROVED IDEAL reference photos for PizzaBurg to help define numeric standards.",
        f"Product: {product['size']} {product['name']}.",
        "Do NOT grade the image. Do NOT pull measurements toward any existing target ranges. Estimate only what is visibly present.",
        "Return measurements for numeric metrics. For quality metrics, return pass/minor/fail.",
        "METRICS:",
    ]
    for m in product["rubric"]:
        if m["type"] == "quality":
            lines.append(f"- {m['key']}: {m['criteria']}")
        else:
            lines.append(f"- {m['key']}: {m['instruction']}")
    return "\n".join(lines)


def openai_measure(raw: bytes, product: dict[str, Any], mode: str, reference_mode: bool = False) -> tuple[dict[str, Any], str, dict[str, Any] | None]:
    api_key = OPENAI_API_KEY.strip()
    if not api_key or api_key == "PASTE_YOUR_OPENAI_API_KEY_HERE":
        raise RuntimeError("Set OPENAI_API_KEY in .env or in your environment before grading or analyzing reference photos.")
    if mode == "high_accuracy":
        model, effort, max_side, detail = HIGH_ACCURACY_MODEL, "medium", 1200, "high"
    else:
        model, effort, max_side, detail = ECO_MODEL, "low", 900, "high"
    client = OpenAI(api_key=api_key)
    prompt = reference_prompt(product) if reference_mode else inspection_prompt(product)
    response = client.responses.create(
        model=model,
        reasoning={"effort": effort},
        instructions="Return only the requested structured measurement object. Be conservative about uncertain counts caused by overlap.",
        input=[{
            "role": "user",
            "content": [
                {"type": "input_text", "text": prompt},
                {"type": "input_image", "image_url": encode_image(raw, max_side=max_side), "detail": detail},
            ],
        }],
        text={"format": {"type": "json_schema", "name": "qa_measurements", "strict": True, "schema": schema_for_rubric(product["rubric"])}, "verbosity": "low"},
    )
    result = json.loads(response.output_text)
    usage = getattr(response, "usage", None)
    usage_dict = usage.model_dump() if usage and hasattr(usage, "model_dump") else None
    return result, model, usage_dict


def numeric_status_and_score(value: float, m: dict[str, Any]) -> tuple[float, str]:
    w = float(m["weight"])
    if m["ideal_min"] <= value <= m["ideal_max"]:
        return w, "Ideal"
    if m["acceptable_min"] <= value <= m["acceptable_max"]:
        return round(w * 0.70, 2), "Acceptable"
    return round(w * 0.20, 2), "Outside range"


def score_inspection(product: dict[str, Any], measurements: dict[str, Any]) -> tuple[float, str, list[dict[str, Any]], list[str], str]:
    raw_total = 0.0
    max_total = sum(float(m["weight"]) for m in product["rubric"])
    rows = []
    improvements = []
    auto_fail = []

    for m in product["rubric"]:
        key, label, typ, weight = m["key"], m["label"], m["type"], float(m["weight"])
        value = measurements.get(key)
        if typ == "quality":
            mapping = {"pass": (weight, "Ideal"), "minor": (round(weight * 0.60, 2), "Needs improvement"), "fail": (0.0, "Fail")}
            pts, status = mapping.get(value, (0.0, "Fail"))
            ideal_text = m["criteria"]
            measured_text = str(value).replace("_", " ").title()
            if value == "minor":
                improvements.append(f"Improve {label.lower()}: {m['criteria']}")
            elif value == "fail":
                improvements.append(f"Correct {label.lower()} before serving: {m['criteria']}")
                auto_fail.append(f"{label} failed the visual standard")
        else:
            num = float(value)
            pts, status = numeric_status_and_score(num, m)
            unit = m.get("unit", "")
            if typ in {"count", "sectors"}:
                measured_text = f"{int(round(num))}{(' '+unit) if unit and not unit.startswith('/') else unit}"
            else:
                measured_text = f"{num:.1f}{unit}"
            ideal_text = f"{m['ideal_min']:g}–{m['ideal_max']:g}{unit}"
            if num < m["ideal_min"]:
                delta = m["ideal_min"] - num
                if typ == "count":
                    improvements.append(f"Add about {max(1, round(delta))} more {label.lower()} to reach {m['ideal_min']:g}–{m['ideal_max']:g}{unit}.")
                elif typ == "sectors":
                    improvements.append(f"Distribute {label.lower()} more evenly; only {int(round(num))} of {int(m['ideal_max'])} sectors meet the target.")
                else:
                    improvements.append(f"Increase {label.lower()} from about {num:.0f}{unit} toward {m['ideal_min']:g}–{m['ideal_max']:g}{unit}.")
            elif num > m["ideal_max"]:
                delta = num - m["ideal_max"]
                if typ == "count":
                    improvements.append(f"Use about {max(1, round(delta))} fewer {label.lower()} to stay within {m['ideal_min']:g}–{m['ideal_max']:g}{unit}.")
                elif typ == "sectors":
                    improvements.append(f"Bring {label.lower()} back to the approved sector target.")
                else:
                    improvements.append(f"Reduce {label.lower()} from about {num:.0f}{unit} toward {m['ideal_min']:g}–{m['ideal_max']:g}{unit}.")
            if status == "Outside range" and typ == "percent" and abs(num - (m["ideal_min"] + m["ideal_max"]) / 2) > 20:
                auto_fail.append(f"{label} is severely outside its approved range")
        raw_total += pts
        rows.append({"key": key, "label": label, "measured": measured_text, "ideal": ideal_text, "score": pts, "max": weight, "status": status})

    score = round((raw_total / max_total) * 100, 1) if max_total else 0
    if measurements.get("major_visual_issue"):
        auto_fail.append("Severe visual issue detected")
    if auto_fail:
        grade = "FAIL"
    elif score >= 90:
        grade = "A — EXCELLENT"
    elif score >= 80:
        grade = "B — PASS"
    elif score >= 70:
        grade = "C — NEEDS IMPROVEMENT"
    else:
        grade = "FAIL"

    if improvements:
        note = " ".join(improvements[:5])
    else:
        note = "No material correction is needed. Maintain the same ingredient quantities, distribution, bake, and presentation consistency."
    return score, grade, rows, auto_fail, note


def inspection_to_dict(row: sqlite3.Row, include_details: bool = True) -> dict[str, Any]:
    d = {
        "id": row["id"], "image_hash": row["image_hash"], "product_id": row["product_id"],
        "branch": row["branch"], "order_number": row["order_number"], "mode": row["mode"],
        "model": row["model"], "score": row["score"], "grade": row["grade"],
        "confidence": row["confidence"], "image_url": f"/api/inspections/{row['id']}/image",
        "created_at": row["created_at"], "previous_inspection_id": row["previous_inspection_id"],
    }
    if include_details:
        d.update(
            measurements=json.loads(row["measurements_json"]), rows=json.loads(row["rows_json"]),
            inspector_note=row["inspector_note"], auto_fail_reasons=json.loads(row["auto_fail_json"]),
            usage=json.loads(row["usage_json"]) if row["usage_json"] else None,
            rubric_snapshot=json.loads(row["rubric_snapshot_json"]),
        )
    return d


@app.get("/")
def index():
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/products")
def list_products(active_only: bool = False):
    with db() as con:
        rows = con.execute("SELECT * FROM products" + (" WHERE active=1" if active_only else "") + " ORDER BY category,name,size").fetchall()
    return [row_to_product(r) for r in rows]


@app.post("/api/products")
async def create_product(payload: dict[str, Any]):
    name = str(payload.get("name", "")).strip()
    if not name:
        raise HTTPException(400, "Product name is required")
    rubric = validate_rubric(payload.get("rubric") or default_rubric())
    now = utc_now()
    with db() as con:
        cur = con.execute(
            "INSERT INTO products(name,category,size,description,rubric_json,active,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
            (name, str(payload.get("category", "Pizza")).strip() or "Pizza", str(payload.get("size", "Large")).strip() or "Large", str(payload.get("description", "")).strip(), json.dumps(rubric), 1, now, now),
        )
        pid = cur.lastrowid
    return get_product(pid)


@app.put("/api/products/{product_id}")
async def update_product(product_id: int, payload: dict[str, Any]):
    current = get_product(product_id)
    rubric = validate_rubric(payload.get("rubric", current["rubric"]))
    with db() as con:
        con.execute(
            "UPDATE products SET name=?,category=?,size=?,description=?,rubric_json=?,active=?,updated_at=? WHERE id=?",
            (
                str(payload.get("name", current["name"])).strip(), str(payload.get("category", current["category"])).strip(),
                str(payload.get("size", current["size"])).strip(), str(payload.get("description", current["description"])).strip(),
                json.dumps(rubric), 1 if payload.get("active", current["active"]) else 0, utc_now(), product_id,
            ),
        )
    return get_product(product_id)


@app.delete("/api/products/{product_id}")
async def delete_product(product_id: int, payload: dict[str, Any]):
    code = str(payload.get("code", ""))
    if not secrets.compare_digest(code, PRODUCT_DELETE_CODE):
        raise HTTPException(403, "Incorrect admin code")

    with db() as con:
        product = con.execute(
            "SELECT name,size FROM products WHERE id=?", (product_id,)
        ).fetchone()
        if not product:
            raise HTTPException(404, "Product not found")
        image_paths = [
            row["image_path"]
            for row in con.execute(
                "SELECT DISTINCT image_path FROM inspections WHERE product_id=?",
                (product_id,),
            ).fetchall()
        ]
        con.execute(
            """UPDATE inspections SET previous_inspection_id=NULL
               WHERE previous_inspection_id IN
               (SELECT id FROM inspections WHERE product_id=?)""",
            (product_id,),
        )
        deleted_inspections = con.execute(
            "SELECT COUNT(*) c FROM inspections WHERE product_id=?", (product_id,)
        ).fetchone()["c"]
        con.execute("DELETE FROM inspections WHERE product_id=?", (product_id,))
        con.execute("DELETE FROM products WHERE id=?", (product_id,))
        unused_image_paths = [
            image_path
            for image_path in image_paths
            if not con.execute(
                "SELECT 1 FROM inspections WHERE image_path=? LIMIT 1", (image_path,)
            ).fetchone()
        ]

    for image_path in unused_image_paths:
        path = (APP_DIR / image_path).resolve()
        if path.is_relative_to(UPLOAD_DIR.resolve()):
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass

    product_ref_dir = (REFERENCE_DIR / str(product_id)).resolve()
    if product_ref_dir.parent == REFERENCE_DIR.resolve() and product_ref_dir.exists():
        try:
            shutil.rmtree(product_ref_dir)
        except OSError:
            pass

    return {
        "deleted": True,
        "product_id": product_id,
        "product_name": product["name"],
        "deleted_inspections": deleted_inspections,
    }


@app.post("/api/grade")
async def grade_endpoint(
    file: UploadFile = File(...), product_id: int = Form(...), mode: str = Form("economy"),
    branch: str = Form(""), order_number: str = Form(""), force_regrade: bool = Form(False),
):
    try:
        raw = await file.read()
        if not raw:
            raise HTTPException(400, "No image received")
        product = get_product(product_id)
        digest = image_hash(raw)
        with db() as con:
            previous = con.execute(
                "SELECT * FROM inspections WHERE image_hash=? AND product_id=? ORDER BY id DESC LIMIT 1",
                (digest, product_id),
            ).fetchone()
        if previous and not force_regrade:
            return {"duplicate": True, "inspection": inspection_to_dict(previous), "message": "This exact image has already been inspected. Loading the saved result uses no API call."}

        measurements, model, usage = openai_measure(raw, product, mode)
        if not measurements.get("image_valid"):
            return {"duplicate": False, "image_valid": False, "measurements": measurements, "model": model, "usage": usage}
        score, grade, rows, auto_fail, note = score_inspection(product, measurements)
        path = save_image(raw, digest)
        with db() as con:
            cur = con.execute(
                """INSERT INTO inspections(image_hash,product_id,branch,order_number,mode,model,score,grade,confidence,image_path,measurements_json,rows_json,inspector_note,auto_fail_json,usage_json,rubric_snapshot_json,previous_inspection_id,created_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    digest, product_id, branch.strip(), order_number.strip(), mode, model, score, grade,
                    int(measurements.get("confidence", 0)), path, json.dumps(measurements), json.dumps(rows), note,
                    json.dumps(auto_fail), json.dumps(usage) if usage else None, json.dumps(product["rubric"]),
                    previous["id"] if previous else None, utc_now(),
                ),
            )
            iid = cur.lastrowid
            saved = con.execute("SELECT * FROM inspections WHERE id=?", (iid,)).fetchone()
        return {"duplicate": False, "image_valid": True, "inspection": inspection_to_dict(saved)}
    except HTTPException:
        raise
    except Exception as e:
        return JSONResponse({"error": str(e)}, status_code=500)


@app.get("/api/inspections")
def list_inspections(product_id: int | None = None, branch: str | None = None, limit: int = 100):
    q = "SELECT i.*, p.name product_name, p.size product_size FROM inspections i JOIN products p ON p.id=i.product_id WHERE 1=1"
    params: list[Any] = []
    if product_id:
        q += " AND i.product_id=?"; params.append(product_id)
    if branch:
        q += " AND i.branch LIKE ?"; params.append(f"%{branch}%")
    q += " ORDER BY i.id DESC LIMIT ?"; params.append(min(max(limit, 1), 500))
    with db() as con:
        rows = con.execute(q, params).fetchall()
    out = []
    for r in rows:
        d = inspection_to_dict(r, include_details=False)
        d["product_name"] = r["product_name"]
        d["product_size"] = r["product_size"]
        out.append(d)
    return out


@app.get("/api/inspections/{inspection_id}")
def get_inspection(inspection_id: int):
    with db() as con:
        row = con.execute("SELECT * FROM inspections WHERE id=?", (inspection_id,)).fetchone()
    if not row:
        raise HTTPException(404, "Inspection not found")
    return inspection_to_dict(row)


@app.delete("/api/inspections/{inspection_id}")
async def delete_inspection(inspection_id: int, payload: dict[str, Any]):
    code = str(payload.get("code", ""))
    if not secrets.compare_digest(code, DELETE_CODE):
        raise HTTPException(403, "Incorrect deletion code")

    with db() as con:
        row = con.execute(
            "SELECT image_path FROM inspections WHERE id=?", (inspection_id,)
        ).fetchone()
        if not row:
            raise HTTPException(404, "Inspection not found")
        image_path = row["image_path"]
        con.execute(
            "UPDATE inspections SET previous_inspection_id=NULL WHERE previous_inspection_id=?",
            (inspection_id,),
        )
        con.execute("DELETE FROM inspections WHERE id=?", (inspection_id,))
        image_still_used = con.execute(
            "SELECT 1 FROM inspections WHERE image_path=? LIMIT 1", (image_path,)
        ).fetchone()

    if not image_still_used:
        path = (APP_DIR / image_path).resolve()
        if path.is_relative_to(UPLOAD_DIR.resolve()):
            try:
                path.unlink(missing_ok=True)
            except OSError:
                # The database record is already deleted; an orphaned image can
                # be cleaned up later if another process temporarily locked it.
                pass

    return {"deleted": True, "inspection_id": inspection_id}


@app.get("/api/inspections/{inspection_id}/image")
def get_inspection_image(inspection_id: int):
    with db() as con:
        row = con.execute("SELECT image_path FROM inspections WHERE id=?", (inspection_id,)).fetchone()
    if not row:
        raise HTTPException(404, "Inspection not found")
    path = APP_DIR / row["image_path"]
    if not path.exists():
        raise HTTPException(404, "Stored image not found")
    return FileResponse(path)


@app.get("/api/dashboard")
def dashboard():
    with db() as con:
        total = con.execute("SELECT COUNT(*) c FROM inspections").fetchone()["c"]
        avg = con.execute("SELECT AVG(score) a FROM inspections").fetchone()["a"]
        passed = con.execute("SELECT COUNT(*) c FROM inspections WHERE grade NOT LIKE 'FAIL%' AND score>=80").fetchone()["c"]
        product_rows = con.execute("""SELECT p.id,p.name,p.size,COUNT(i.id) inspections,AVG(i.score) avg_score,
            SUM(CASE WHEN i.grade NOT LIKE 'FAIL%' AND i.score>=80 THEN 1 ELSE 0 END) passed
            FROM products p LEFT JOIN inspections i ON i.product_id=p.id GROUP BY p.id ORDER BY inspections DESC""").fetchall()
        branch_rows = con.execute("""SELECT COALESCE(NULLIF(branch,''),'Unspecified') branch,COUNT(*) inspections,AVG(score) avg_score,
            SUM(CASE WHEN grade NOT LIKE 'FAIL%' AND score>=80 THEN 1 ELSE 0 END) passed
            FROM inspections GROUP BY COALESCE(NULLIF(branch,''),'Unspecified') ORDER BY inspections DESC LIMIT 20""").fetchall()
    return {
        "total": total, "average_score": round(avg or 0, 1), "pass_rate": round((passed / total * 100) if total else 0, 1),
        "products": [dict(r) for r in product_rows], "branches": [dict(r) for r in branch_rows],
    }


@app.post("/api/products/{product_id}/calibrate")
async def calibrate_product(product_id: int, files: list[UploadFile] = File(...), mode: str = Form("high_accuracy")):
    product = get_product(product_id)
    if not files:
        raise HTTPException(400, "Upload at least one approved reference image")
    if len(files) > 20:
        raise HTTPException(400, "Use at most 20 reference images at a time")
    runs = []
    product_ref_dir = REFERENCE_DIR / str(product_id)
    product_ref_dir.mkdir(parents=True, exist_ok=True)
    for idx, f in enumerate(files):
        raw = await f.read()
        if not raw:
            continue
        digest = image_hash(raw)
        ref_path = product_ref_dir / f"{digest[:16]}.jpg"
        if not ref_path.exists():
            try:
                img = Image.open(io.BytesIO(raw)).convert("RGB"); img.thumbnail((1600,1600)); img.save(ref_path,"JPEG",quality=88,optimize=True)
            except Exception:
                ref_path.write_bytes(raw)
        measurements, model, usage = openai_measure(raw, product, mode, reference_mode=True)
        runs.append({"file": f.filename, "measurements": measurements, "model": model, "usage": usage})
    if not runs:
        raise HTTPException(400, "No valid images received")

    suggestions = []
    for m in product["rubric"]:
        if m["type"] == "quality":
            vals = [r["measurements"].get(m["key"]) for r in runs]
            suggestions.append({"key": m["key"], "label": m["label"], "type": "quality", "observed": vals, "suggested": None})
            continue
        vals = [float(r["measurements"][m["key"]]) for r in runs if r["measurements"].get("image_valid", True)]
        if not vals:
            continue
        obs_min, obs_max = min(vals), max(vals)
        if m["type"] == "count":
            ideal_min = math.floor(obs_min) - 1
            ideal_max = math.ceil(obs_max) + 1
            pad = max(2, round((ideal_max - ideal_min) * 0.25))
        elif m["type"] == "sectors":
            ideal_min, ideal_max, pad = math.floor(obs_min), math.ceil(obs_max), 1
        else:
            ideal_min = max(0, math.floor(obs_min - 2))
            ideal_max = min(100, math.ceil(obs_max + 2))
            pad = 3
        suggestions.append({
            "key": m["key"], "label": m["label"], "type": m["type"],
            "observed_min": round(obs_min, 1), "observed_max": round(obs_max, 1),
            "suggested": {
                "ideal_min": max(0, ideal_min), "ideal_max": ideal_max,
                "acceptable_min": max(0, ideal_min - pad), "acceptable_max": ideal_max + pad,
            },
        })
    return {"product": product, "images_analyzed": len(runs), "runs": runs, "suggestions": suggestions,
            "note": "These are AI-derived suggestions from approved reference photos. Review the ranges before applying them; manual recipe standards remain preferable when known."}


@app.post("/api/products/{product_id}/apply-calibration")
async def apply_calibration(product_id: int, payload: dict[str, Any]):
    product = get_product(product_id)
    changes = {str(x["key"]): x for x in payload.get("suggestions", []) if x.get("suggested")}
    rubric = []
    for m in product["rubric"]:
        n = dict(m)
        if m["key"] in changes and m["type"] != "quality":
            s = changes[m["key"]]["suggested"]
            for k in ("ideal_min", "ideal_max", "acceptable_min", "acceptable_max"):
                n[k] = float(s[k])
        rubric.append(n)
    rubric = validate_rubric(rubric)
    with db() as con:
        con.execute("UPDATE products SET rubric_json=?,updated_at=? WHERE id=?", (json.dumps(rubric), utc_now(), product_id))
    return get_product(product_id)


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("app:app", host="127.0.0.1", port=8000, reload=False)
