// node --test: lớp che thêm cho model đám mây (số thẻ, ngày sinh, mã y tế, biển số). Dữ liệu giả.
import assert from "node:assert/strict";
import test from "node:test";
import { cloudSafe } from "./attachments.mjs";
import { luhn, maskSensitive } from "./sensitive.mjs";

const CASES = [
  ["thẻ 4111 1111 1111 1111 hết hạn", "thẻ [SỐ THẺ] hết hạn"],
  ["số 4111111111111112 không qua Luhn", "số 4111111111111112 không qua Luhn"],
  ["ngày sinh: 12/03/1985, NS 1990, sinh năm 1978", "ngày sinh: [NGÀY SINH], NS [NGÀY SINH], sinh năm [NGÀY SINH]"],
  ["phát sinh 12/03/2025 khoản phí", "phát sinh 12/03/2025 khoản phí"],
  ["mã BN: 24001234, số hồ sơ 2026/HS-0099", "mã BN: [MÃ Y TẾ], số hồ sơ [MÃ Y TẾ]"],
  ["thẻ BHYT DN4010123456789 và DN4010123456789", "thẻ BHYT [MÃ Y TẾ] và [MÃ Y TẾ]"],
  ['{"birth_date":"1985-03-12","patient_id":"P-0001","name":"x"}', '{"birth_date":"[NGÀY SINH]","patient_id":"[MÃ Y TẾ]","name":"x"}'],
  ["xe 51F-123.45 và 30A12345", "xe [BIỂN SỐ] và [BIỂN SỐ]"],
  // kết quả tool của ví (token ghi, riêng tư tắt): insured_birth, birth; cả JSON lồng trong chuỗi
  ['{"insured_birth":"1990-03-15","birth":"2025-08"}', '{"insured_birth":"[NGÀY SINH]","birth":"[NGÀY SINH]"}'],
  ['{\\"insured_birth\\":\\"1990-03-15\\"}', '{\\"insured_birth\\":\\"[NGÀY SINH]\\"}'],
  // không đụng dữ liệu thị trường, ngày giao dịch, khối lượng
  ["HPG 1000 cp giá 25.5 ngày 11/12/2026, KL 18,097,909", "HPG 1000 cp giá 25.5 ngày 11/12/2026, KL 18,097,909"],
  ["VN-Index 1250.5 tăng 12.3 điểm, lệnh 2026-12-12", "VN-Index 1250.5 tăng 12.3 điểm, lệnh 2026-12-12"],
];

test("che số thẻ, ngày sinh, mã y tế, biển số; không đụng số liệu thị trường", () => {
  for (const [raw, expected] of CASES) assert.equal(maskSensitive(raw), expected, raw);
});

test("Luhn", () => {
  assert.equal(luhn("4111 1111 1111 1111"), true);
  assert.equal(luhn("0000000000000000"), false);
  assert.equal(luhn("123"), false);
});

test("cloudSafe che cả giá trị nằm dưới khoá ngày sinh / mã bệnh nhân", () => {
  assert.equal(cloudSafe("1985-03-12", "birth_date"), "[NGÀY SINH]");
  assert.equal(cloudSafe("BN-77", "ma_bn"), "[MÃ Y TẾ]");
  assert.equal(cloudSafe("ghi chú", "note"), "ghi chú");
});
