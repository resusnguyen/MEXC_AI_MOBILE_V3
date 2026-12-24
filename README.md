# MEXC AI MOBILE V3 - DEMO

## Deploy trên Streamlit Community Cloud
1. Tạo GitHub repository mới, ví dụ `MEXC_AI_MOBILE_V3`.
2. Upload `app.py` và `requirements.txt` ở thư mục gốc.
3. Vào https://share.streamlit.io/ và chọn repository.
4. Main file path: `app.py`.
5. Deploy. Mở URL bằng Chrome trên Android.

## Tính năng
- Dữ liệu Futures USDT công khai từ các sàn được chọn: MEXC, Binance USD-M, Bybit, OKX, Bitget, Gate.io, BingX.
- Tối đa 50 cặp mỗi vòng trên tất cả sàn đã chọn.
- H1 dùng EMA20/50/100/200 + RSI14 + EMA9 của RSI14.
- RSI cần tạo đáy/đỉnh gần đây rồi quay đầu; EMA9 RSI phải cùng hướng.
- M15/M5 là bộ lọc thời điểm vào, không được đảo ngược xu hướng H1.
- Tự quét mục tiêu 60 giây khi app đang mở; tự refresh giao diện 5 giây.
- Paper positions, PnL, vốn ban đầu, Balance, Equity, SL/TP, chart, logo coin (nếu CDN có icon) và lịch sử CSV.
- Không dùng API key, không gửi lệnh thật.

## Lưu ý quan trọng
- Bật `Tự mở lệnh DEMO` chỉ khi đã kiểm tra dữ liệu và logic. Mặc định tắt.
- Mỗi sàn có thể lỗi hoặc giới hạn API riêng; app sẽ bỏ qua sàn không kết nối được.
- 50 cặp là tổng cộng chia cho các sàn đang chọn, không phải 50 cặp mỗi sàn.
- Streamlit Cloud miễn phí không đảm bảo chạy nền 24/7. Nếu app ngủ/khởi động lại, SQLite cục bộ có thể mất dữ liệu.
- PnL/khớp lệnh mô phỏng chưa mô phỏng đầy đủ funding, thanh lý, phí theo từng sàn, lot size và precision contract.
- Đây là bản thử nghiệm kỹ thuật, chưa nên dùng tiền thật.
