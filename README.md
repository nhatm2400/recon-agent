# recon-agent

Đối soát ba nguồn: đơn hàng, file quyết toán của cổng thanh toán và sao kê ngân hàng. Luật cố định khớp phần rõ ràng. Phần lệch sẽ do agent điều tra và đề xuất cách xử lý; chỉ khi con người duyệt thì hệ thống mới ghi sổ.

**Trạng thái:** xong bước 1 trong 4 bước. Chưa có agent, chưa có bước duyệt, chưa ghi sổ.

| Bước | Nội dung | Trạng thái |
|---|---|---|
| 1 | Sinh dữ liệu giả có đáp án, khớp bằng luật, bộ chấm điểm | Xong |
| 2 | Agent điều tra case lệch qua MCP, chỉ có quyền đọc và đề xuất | Chưa |
| 3 | Duyệt, ghi sổ đúng một lần, nhật ký, test gây lỗi | Chưa |
| 4 | Giao diện duyệt, bản chạy thử công khai | Chưa |

## Chạy thử

Cần Python 3.10 trở lên. Phần chạy chính không cần thư viện ngoài.

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
python -m recon generate          # 5.000 đơn hàng vào data/
python -m recon run               # khớp, phân loại, chấm điểm
pytest -q
```

## Các loại lệch

| Mã | Nghĩa |
|---|---|
| `fee_mismatch` | Cổng thu phí khác hợp đồng (2,2%) |
| `timing` | Thanh toán đúng ngày cuối kỳ nên tiền về sau ngày chốt sao kê |
| `duplicate` | Khách trả hai lần cho một đơn |
| `refund_unrecorded` | Cổng đã hoàn tiền nhưng đơn hàng vẫn ghi đã thanh toán |
| `missing_record` | Thiếu bản ghi ở cổng hoặc ở ngân hàng |
| `wrong_ref` | Tiền đã về nhưng nội dung chuyển khoản sai hoặc thiếu mã đơn |

Phí đúng hợp đồng không phải là lệch: luật tự trừ phí rồi khớp.

## Nguyên tắc khớp

Một đơn chỉ được khớp khi mã đơn, số tiền, phí và ngày tiền về đều đúng ở cả ba nguồn. Sai một chi tiết thì thành case cần xem xét. Khớp nhầm nguy hiểm hơn bỏ sót, vì case bỏ sót còn có người xem lại.

## Mốc "chỉ luật"

Đây là điểm mà agent ở bước 2 phải vượt qua. Kết quả với `--n 5000 --seed 7`:

- Tự khớp 4.667 trên 5.000 đơn, khớp nhầm 0, báo động giả 0.
- Trong 333 case lệch, phân loại đúng 289 (86,8%), sai 0, chuyển người xử lý 44.

| Nhóm | Đúng | Tổng |
|---|---|---|
| Dễ | 289 | 292 |
| Khó | 0 | 41 |

Case khó là khi nội dung chuyển khoản không có mã, tên chỉ còn một phần (`C LINH CK TIEN DON HANG`), hoặc có khoản tiền trùng ngày, trùng số nhưng của người khác. Luật được viết để không đoán trong các case này, nên 0 là do thiết kế. Con số cần nhìn ở bước 2 là nhóm khó và số lần gắn sai dòng tiền.

## Giới hạn

- Dữ liệu là giả và do cùng người viết luật sinh ra. Kết quả cho thấy bộ chấm và luật chạy đúng, không cho biết độ chính xác trên dữ liệu thật.
- Mỗi giao dịch ứng với một dòng sao kê. Nhiều cổng thật chuyển gộp một khoản cho cả ngày; trường hợp này chưa làm.
- Tiền luôn về sau một ngày, chưa tính cuối tuần và ngày lễ.
- Mỗi đơn có tối đa một lỗi. Chưa có đơn vừa lệch phí vừa sai mã.
- Các loại lệch dựng theo cách đối soát phổ biến, chưa kiểm với kế toán thật.

## Cấu trúc

| Tệp | Việc |
|---|---|
| `src/recon/models.py` | Kiểu dữ liệu, hằng số hợp đồng, đọc và kiểm CSV |
| `src/recon/generate.py` | Sinh dữ liệu giả và đáp án |
| `src/recon/match.py` | Khớp bằng luật |
| `src/recon/baseline.py` | Phân loại case bằng if/else |
| `src/recon/score.py` | Chấm điểm |
