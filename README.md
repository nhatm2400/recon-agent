# recon-agent

Đối soát ba nguồn: đơn hàng, file quyết toán của cổng thanh toán và sao kê ngân hàng. Luật cố định khớp phần rõ ràng. Phần còn lại cần đọc hiểu nội dung chuyển khoản thì giao cho agent. Agent chỉ đề xuất; con người duyệt thì hệ thống mới ghi sổ.

**Trạng thái:** agent đã được thiết kế lại theo lỗi đo được ở ba lần chạy đầu và đang được đo trên bộ dữ liệu mới. Chưa có bước duyệt, chưa ghi sổ.

| Bước | Nội dung | Trạng thái |
|---|---|---|
| 1 | Sinh dữ liệu giả có đáp án, khớp bằng luật, bộ chấm điểm | Xong |
| 2 | Agent đọc nội dung chuyển khoản qua MCP, chỉ có quyền đọc và đề xuất | Đang đo |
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
python -m recon agent             # bị ngắt thì chạy lại để làm tiếp
python -m recon run --errors      # chấm lại, in từng case agent làm sai
```

Muốn đổi mô hình thì đặt `GEMINI_MODEL`. Mỗi mô hình có file kết quả riêng nên so được nhiều mô hình trên cùng dữ liệu.

## Các loại lệch

| Mã | Nghĩa |
|---|---|
| `fee_mismatch` | Cổng thu phí khác hợp đồng (2,2%) |
| `timing` | Thanh toán đúng ngày cuối kỳ nên tiền về sau ngày chốt sao kê |
| `duplicate` | Khách trả hai lần cho một đơn |
| `refund_unrecorded` | Cổng đã hoàn tiền nhưng đơn hàng vẫn ghi đã thanh toán |
| `missing_record` | Thiếu bản ghi ở cổng hoặc ở ngân hàng |
| `wrong_ref` | Tiền đã về nhưng nội dung chuyển khoản sai hoặc thiếu mã đơn |
| `unknown` | Dữ liệu không đủ để kết luận, phải có người xem |

Phí đúng hợp đồng không phải là lệch: luật tự trừ phí rồi khớp.

Một đơn chỉ được khớp khi mã đơn, số tiền, phí và ngày tiền về đều đúng ở cả ba nguồn. Sai một chi tiết thì thành case cần xem xét. Khớp nhầm nguy hiểm hơn bỏ sót, vì case bỏ sót còn có người xem lại.

## Agent

Luật giải được khoảng 88% số case lệch. Phần còn lại là khi tiền về đúng ngày, đúng số nhưng nội dung không có mã đơn, chỉ có kiểu `chong a chi tra tien binh giu nhiet`. Phải đọc hiểu thì mới biết khoản này của khách tên Chi, không phải của khách tên Bình.

```
dòng tiền chưa rõ của ai
  -> code bỏ mã giao dịch, số và tên chủ tài khoản do ngân hàng thêm vào
  -> Gemini đọc từng lô 20 dòng qua MCP, liệt kê mọi tên người rồi chọn tên khách được trả tiền
  -> code kiểm tên chép ra, sai thì trả lại kèm lý do để đọc lại
  -> code so tên với các đơn đang chờ tiền, ra kết luận, lý do và việc cần làm
  -> chờ người duyệt
```

**Mô hình chỉ đọc, code quyết định.** Ranh giới này có được sau ba lần đo (xem phần kết quả):

- Mô hình không được cho biết tên khách đang chờ tiền, nên không thể đoán theo.
- Tên phải được chép nguyên văn. Nếu có vẻ thiếu họ hay chữ viết tắt đứng cạnh, như `PHUC HOANG` mà chép là `PHUC`, thì mô hình bị hỏi lại một lần.
- So tên: tên gọi phải trùng, các chữ còn lại phải nằm trong tên khách hoặc là chữ viết tắt đúng. Tên chủ tài khoản do ngân hàng thêm vào được code dùng để phân biệt hai người trùng tên.
- Chỉ gắn tiền khi đúng một dòng khớp đúng một khách.
- Các trường hợp sau luôn chuyển người xử lý: hai khách cùng khớp một dòng; có dòng không ghi tên ai; `CHI ck tien` (chị nào đó hay khách tên Chi?); `vo Khoi ck` (vợ của Khôi hay Võ Khôi?); khách có tên trong nội dung nhưng tiền lại trả cho người khác; đọc 4 lượt vẫn không hợp lệ.
- Nội dung chuyển khoản do người lạ viết nên chỉ được coi là dữ liệu. Dòng nào nói về cách đọc hay về các dòng khác, thay vì nói về khoản tiền của chính nó, thì cũng chuyển người.
- MCP server không có công cụ ghi sổ và không đọc file đáp án. Nếu mô hình bị lừa, điều tệ nhất xảy ra là một đề xuất sai để người duyệt xem.

## Dữ liệu và cách chấm

Có hai bộ, cả hai đều là dữ liệu giả:

- **Bộ sinh tự động** (`python -m recon generate --seed N`): 5.000 đơn, 22 cách viết nội dung chuyển khoản, tên ngân hàng tự thêm vào, tên hàng hóa trông giống tên người (`giay nam`, `son moi`), nhiều khách trùng tên, khoản tiền trùng ngày trùng số của người khác, và cả câu lệnh gài vào nội dung để lừa mô hình.
- **Hai bộ viết tay** (`python -m recon generate --memos eval/memos.csv --data data-tay`): 90 và 102 nội dung chuyển khoản không theo mẫu của bộ sinh, để kiểm tra mô hình có đọc hiểu thật không. Bộ một đã dùng để tìm lỗi. Bộ hai (`eval/memos_2.csv`) viết sau đó và chưa dùng để sửa gì.

Ba con số cần nhìn:

1. **Gắn nhầm tiền**: đem tiền của người khác gắn vào đơn. Phải bằng 0.
2. **Nhóm khó**: các case luật không giải được hoặc có khoản tiền dễ nhầm. Mục tiêu từ 95%.
3. **Chuyển người không cần thiết**: case có đủ căn cứ mà vẫn đẩy cho người.

Seed nào đã dùng để tìm lỗi thì không dùng để đo nữa.

## Kết quả

Hai mốc để so, tính trên 60 bộ dữ liệu (seed 200 đến 259, 300.000 đơn):

| Cách làm | Nhóm khó | Gắn nhầm tiền |
|---|---|---|
| Luật và so tên, không dùng mô hình | 2.157/3.083 (70,0%) | 280 |
| Nếu mọi tên đều được đọc đúng | 3.083/3.083 | 0 |

Dòng thứ hai cho biết phần code phía sau mô hình không tự gây lỗi trên dữ liệu này: lỗi còn lại, nếu có, là do đọc sai tên.

Ba lần đo đầu dùng thiết kế cũ và bộ dữ liệu cũ, dễ hơn (chỉ có 4 cách viết), mô hình là gemini-3.5-flash-lite:

| Lần | Seed | Nhóm khó | Gắn nhầm tiền | Rút ra |
|---|---|---|---|---|
| 1 | 7 | 27/41 (65,9%) | 14 | Agent ghi rõ tên không khớp mà vẫn gắn tiền: định nghĩa nhãn trong prompt thiếu ý "tiền phải của chính khách đó" |
| 2 | 11, 12 | 73/86 (84,9%) | 7 | Agent so tên sai cả hai chiều. Một luật so tên đơn giản đúng 77/86 và không gắn nhầm, nên việc so tên chuyển sang code |
| 3 | 13, 14 | 65/72 (90,3%) | 0 | Cả 7 lỗi là chọn `unknown` quá sớm, nên việc kết luận cũng chuyển sang code |

Đến đây mô hình chỉ còn một việc là đọc tên. Vì vậy agent được viết lại: đọc theo lô thay vì từng case, nên 5.000 đơn chỉ cần vài lần gọi mô hình thay vì vài trăm lần.

## Giới hạn

- Dữ liệu là giả và do cùng người viết luật sinh ra. Kết quả không cho biết độ chính xác trên dữ liệu thật.
- Phần người gửi tự viết trong nội dung chuyển khoản được gửi tới Gemini, trong đó có tên người. Dữ liệu ở đây là giả; với dữ liệu thật phải che hoặc dùng mô hình nội bộ.
- Mới tách được tên chủ tài khoản trong nội dung kiểu Vietcombank (`MBVCB...CT tu`). Ngân hàng khác ghi kiểu khác thì mô hình đọc nguyên cả dòng.
- Mỗi giao dịch ứng với một dòng sao kê, và nội dung khách viết được giữ nguyên. Nhiều cổng thật chuyển gộp một khoản cho cả ngày; trường hợp này chưa làm.
- Tiền luôn về sau một ngày, chưa tính cuối tuần và ngày lễ.
- Mỗi đơn có tối đa một lỗi. Chưa có đơn vừa lệch phí vừa sai mã.
- Các loại lệch dựng theo cách đối soát phổ biến, chưa kiểm với kế toán thật.

## Cấu trúc

| Tệp | Việc |
|---|---|
| `src/recon/models.py` | Kiểu dữ liệu, hằng số hợp đồng, đọc và kiểm CSV |
| `src/recon/memos.py` | Các cách viết nội dung chuyển khoản |
| `src/recon/generate.py` | Sinh dữ liệu giả và đáp án |
| `src/recon/match.py` | Khớp bằng luật |
| `src/recon/baseline.py` | Phân loại case bằng luật; luật so tên để làm đối thủ của agent |
| `src/recon/proposals.py` | Kiểm tên mô hình chép ra, so tên và ra đề xuất |
| `src/recon/server.py` | MCP server cho agent |
| `src/recon/agent.py` | Vòng lặp của agent và prompt |
| `src/recon/gemini.py` | Gọi Gemini qua REST |
| `src/recon/score.py` | Chấm điểm |
| `eval/` | Nội dung chuyển khoản viết tay |
