# Vận hành cục bộ — Kiểm tra chất lượng dữ liệu (`evals/`)

Tài liệu lệnh chạy cục bộ trên Windows PowerShell cho lát cắt `evals/` (sử dụng `.venv-dbt` có sẵn `duckdb` và `dbt-duckdb`).

## 1. Chạy trên fixture offline

Dựng DuckDB từ `tests/fixtures/openfda_dbt_sample.jsonl` rồi chạy `evals` kèm kiểm định `golden-set/` (tắt ngưỡng freshness `30` ngày):

```powershell
.venv-dbt\Scripts\dbt.exe build --project-dir dbt --profiles-dir dbt
.venv-dbt\Scripts\python.exe -m evals.data_quality --fixture
```

Kỳ vọng: `overall_status = WARN` (do fixture cố ý chứa `1` dòng JSON hỏng và `1` dòng `effective_time="2025"`, kèm `2` cảnh báo từ `dbt`), `golden_set_cases = PASS`, exit code `0`.

## 2. Chạy trên dữ liệu thật (`data/raw/` & `data/warehouse/`)

Dựng DuckDB từ `data/raw/openfda_drug_label/records.jsonl` rồi chạy `evals` (bật kiểm tra freshness `30` ngày theo `MAX(ingest_date)`):

```powershell
.venv-dbt\Scripts\dbt.exe build --project-dir dbt --profiles-dir dbt --vars '{"raw_records_path": "data/raw/openfda_drug_label/records.jsonl"}'
.venv-dbt\Scripts\python.exe -m evals.data_quality
```

Xuất báo cáo JSON ra thư mục gitignored `data/evals/`:

```powershell
.venv-dbt\Scripts\python.exe -m evals.data_quality --format json --out data\evals\openfda_eval.json
```

Mã thoát: `0` khi đạt `PASS` hoặc `WARN`; `1` khi có `FAIL` (lệch đối soát, sai `golden-set`, lỗi đọc JSON/DuckDB, hoặc có `dbt test` bị `fail`/`error`).

## 3. Chạy kiểm thử tự động

- Môi trường chuẩn / CI (không cần `duckdb`, bỏ qua có lý do `test_integration_duckdb_evals.py`):

```powershell
py -m unittest discover -s tests -v
```

- Môi trường `.venv-dbt` (chạy đầy đủ cả unit test lẫn test tích hợp DuckDB):

```powershell
.venv-dbt\Scripts\python.exe -m unittest discover -s tests -v
.venv\Scripts\ruff.exe check .
```
