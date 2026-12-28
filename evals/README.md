# Evaluations (`evals/`)

Kiểm tra chất lượng dữ liệu độc lập bằng Python cho lát cắt `openFDA` (`M02` → `dbt` `M03–M05`), không viết lại các test đã có trong `dbt test`.

## Phạm vi kiểm tra

- **Đối soát JSONL nguồn vs DuckDB:** Đếm số dòng khác rỗng, dòng JSON hợp lệ, dòng JSON hỏng, số `set_id` phân biệt trong JSONL rồi đối chiếu với `stg_openfda_drug_labels` và `mart_drug_labels` (`FAIL` nếu lệch hoặc `mart` rỗng; `WARN` nếu có dòng JSON hỏng).
- **Tỷ lệ khuyết thiếu & ngày lỗi:** Báo số lượng và tỷ lệ (%) bản ghi thiếu nhánh `openfda`, thiếu `warnings`, hoặc có `effective_time_raw` không parse được sang `effective_date` (`WARN` khi `> 0`).
- **Độ mới dữ liệu (`freshness`):** Hiển thị `MAX(ingest_date)` từ `mart_drug_labels` và cảnh báo `WARN` (không `FAIL`) nếu quá `30` ngày; tự động tắt khi chạy `--fixture`.
- **Golden set offline (`golden-set/`):** [openfda_drug_labels_expected.json](golden-set/openfda_drug_labels_expected.json) định nghĩa `8` ca biên và số dòng kỳ vọng (`14` → `13` → `11`) suy diễn bằng tay từ `tests/fixtures/openfda_dbt_sample.jsonl` (`FAIL` nếu sai lệch).
- **Tổng hợp `dbt test`:** Đọc `dbt/target/run_results.json` để đưa kết quả `pass` / `warn` / `fail` / `error` vào cùng báo cáo (`FAIL` nếu có test/model lỗi).

## Chạy nhanh qua `.venv-dbt`

Chạy trên fixture offline (sau `dbt build --project-dir dbt --profiles-dir dbt`):

```powershell
.venv-dbt\Scripts\python.exe -m evals.data_quality --fixture
```

Chạy trên dữ liệu thật trong `data/warehouse/healthbeauty.duckdb` và xuất JSON ra `data/evals/`:

```powershell
.venv-dbt\Scripts\python.exe -m evals.data_quality --format json --out data\evals\openfda_eval.json
```

Xem [ops/openfda-evals.md](../ops/openfda-evals.md) để chạy đầy đủ cùng bước `dbt build` / `dbt test`.
