# recon-agent

Đối soát ba nguồn: đơn hàng, file quyết toán của cổng thanh toán và sao kê ngân hàng. Luật cố định khớp phần rõ ràng. Phần lệch do agent điều tra và đề xuất cách xử lý; chỉ khi con người duyệt thì hệ thống mới ghi sổ.

**Trạng thái:** đã có agent và đo ba lần. Lần 3 không gắn nhầm khoản nào nhưng nhóm khó mới đúng 90,3%. Bản sửa sau lần 3 chưa đo với mô hình thật. Chưa có bước duyệt, chưa ghi sổ.

| Bước | Nội dung | Trạng thái |
|---|---|---|
| 1 | Sinh dữ liệu giả có đáp án, khớp bằng luật, bộ chấm điểm | Xong |
| 2 | Agent điều tra case lệch qua MCP, chỉ có quyền đọc và đề xuất | Đang đo |
| 3 | Duyệt, ghi sổ đúng một lần, nhật ký, test gây lỗi | Chưa |
| 4 | Giao diện duyệt, bản chạy thử công khai | Chưa |

## Chạy thử

Cần Python 3.11 trở lên.

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
python -m recon generate          # 5.000 đơn hàng vào data/
python -m recon run               # khớp, phân loại, chấm điểm
pytest -q
```

Chạy agent cần khóa Gemini API. Đặt khóa vào `.env` (file này không lên git):

```powershell
Copy-Item .env.example .env       # rồi điền GEMINI_API_KEY
python -m recon agent --limit 3   # thử 3 case trước
python -m recon agent             # phần còn lại, bị ngắt thì chạy lại để làm tiếp
python -m recon run               # so "chỉ luật" với "luật + agent"
```

`python -m recon agent --scope all` cho agent xử lý mọi case lệch, để so thêm phương án "chỉ agent".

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

## Agent

```
case luật không giải được
  -> agent (Gemini) -> MCP server: get_case, search_unlinked_bank, propose
                         -> code kiểm đề xuất -> data/proposals-*.jsonl -> chờ người duyệt
```

- MCP server không có công cụ ghi sổ và không đọc file đáp án.
- Mỗi đề xuất phải khớp số liệu: gắn dòng tiền thì đúng ngày, đúng số tiền, dòng đó chưa thuộc đơn khác. Sai thì bị trả lại kèm lý do.
- Mô hình chỉ đọc: chép tên người trong từng dòng sao kê tìm được. Code so tên đó với tên khách và quyết định dòng nào là tiền của khách. Kết luận trái với kết quả so tên thì bị trả lại.
- Tên chép ra phải có thật trong nội dung chuyển khoản. Bỏ mất họ hoặc chữ viết tắt đứng cạnh thì phải chép lại, để `PHUC HOANG` không bị đọc thành `PHUC`.
- So tên: tên gọi phải trùng, các chữ còn lại phải nằm trong tên khách, chữ viết tắt phải khớp. Hai dòng cùng của khách thì chuyển người xử lý.
- Hai đơn cùng nhận được một khoản tiền (`C TRANG`, hai khách cùng tên Trang) thì cả hai chuyển người xử lý, thay vì để đơn chạy trước được nhận.
- Đã chép tên thì phải theo kết quả so tên, kể cả khi mô hình muốn chọn `unknown`.
- Agent không lấy được dòng tiền mà luật đã gắn cho đơn khác.
- Việc cần làm (gắn tiền, tra soát, hoàn khoản thừa...) do code chọn theo loại lệch, mô hình không tự nghĩ ra.
- Sau 6 lượt chưa kết luận được thì case chuyển cho người xử lý.
- Nội dung chuyển khoản do người lạ viết nên chỉ được coi là dữ liệu. Nếu mô hình vẫn bị lừa, điều tệ nhất nó làm được là gửi một đề xuất sai để người duyệt xem.

## Mốc "chỉ luật"

Đây là điểm mà agent phải vượt qua. Kết quả với `--n 5000 --seed 7`:

- Tự khớp 4.667 trên 5.000 đơn, khớp nhầm 0, báo động giả 0.
- Trong 333 case lệch, phân loại đúng 290 (87,1%), sai 0, chuyển người xử lý 43.

| Nhóm | Đúng | Tổng |
|---|---|---|
| Dễ | 290 | 292 |
| Khó | 0 | 41 |

Case khó là khi nội dung chuyển khoản không có mã, tên chỉ còn một phần (`C LINH CK TIEN DON HANG`), hoặc có khoản tiền trùng ngày, trùng số nhưng của người khác. Luật được viết để không đoán trong các case này, nên 0 là do thiết kế. Với agent, hai con số cần nhìn là nhóm khó và số lần gắn nhầm tiền.

## Kết quả đo agent

Mục tiêu: đúng từ 95% nhóm khó và không gắn nhầm khoản nào.

| Lần | Mô hình | Seed | Nhóm khó | Gắn nhầm tiền |
|---|---|---|---|---|
| 1 | gemini-3.5-flash-lite | 7 | 27/41 (65,9%) | 14 |
| 2 | gemini-3.5-flash-lite | 11 | 39/45 (86,7%) | 4 |
| 2 | gemini-3.5-flash-lite | 12 | 34/41 (82,9%) | 3 |
| 3 | gemini-3.5-flash-lite | 13 | 34/40 (85,0%) | 0 |
| 3 | gemini-3.5-flash-lite | 14 | 31/32 (96,9%) | 0 |

Ở lần 1, cả 14 lần gắn nhầm đều là tiền của người lạ. Nhiều lần agent ghi rõ trong lý do rằng tên không khớp mà vẫn chọn `wrong_ref`, vì prompt định nghĩa nhãn này là "nội dung sai hoặc thiếu mã đơn", không nói tiền phải là của chính khách đó. Đã sửa định nghĩa và bắt agent nêu bằng chứng trước.

Ở lần 2, agent tự đánh giá khoản tiền có phải của khách không, và đánh giá sai cả hai chiều: nhận tiền của `HOANG T. PHUC` cho khách Vũ Thị Phúc, nhưng lại từ chối `C HA` của khách tên Hà. Trên cùng hai seed này, một luật so tên gọi và họ đúng 77/86 và không gắn nhầm khoản nào, tức là tốt hơn agent (73/86, gắn nhầm 7). Vì vậy việc so tên được chuyển sang code.

Ở lần 3, agent đúng 65/72 và không gắn nhầm; luật so tên trên cùng dữ liệu đúng 63/72 và gắn nhầm 1. Cả 7 đơn chưa giải được đều có từ hai dòng tiền trở lên: mô hình chép tên đúng nhưng chọn `unknown` quá sớm. Đã sửa để code không nhận `unknown` khi tên đã đủ rõ. Tính lại bằng chính các tên mô hình đã chép ở lần 3 thì đúng 70/72, gắn nhầm 0; đây là số tính lại, chưa phải số đo mới. Hai đơn còn lại là hai khách cùng tên Trang và một khoản tiền chỉ ghi `C TRANG`.

Seed nào đã dùng để tìm lỗi thì không dùng để đo nữa. Lần sau đo trên seed 15 và 16.

## Giới hạn

- Dữ liệu là giả và do cùng người viết luật sinh ra. Kết quả cho thấy bộ chấm và luật chạy đúng, không cho biết độ chính xác trên dữ liệu thật.
- Trên dữ liệu giả này, một luật so tên khách đơn giản cũng giải được khoảng 88% nhóm khó (đo riêng trên 6 seed, không nằm trong repo). Agent phải hơn mức đó thì mới đáng dùng.
- Nội dung chuyển khoản mơ hồ chỉ có 4 mẫu câu. Nếu viết sẵn danh sách từ của 4 mẫu này để đọc tên thì không cần mô hình cũng đúng hết. Muốn chứng minh mô hình có ích thì phải thêm nhiều cách viết hơn.
- Tên khách và nội dung chuyển khoản được gửi tới Gemini. Dữ liệu ở đây là giả; với dữ liệu thật phải che hoặc dùng mô hình nội bộ.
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
| `src/recon/server.py` | MCP server cho agent |
| `src/recon/proposals.py` | Kiểm và lưu đề xuất |
| `src/recon/agent.py` | Vòng lặp của agent và prompt |
| `src/recon/gemini.py` | Gọi Gemini qua REST |
