// Lớp che THÊM chỉ cho model đám mây (chạy trong cloudSafe, sau khi bỏ nội dung <file>): những thứ bảng bí danh không
// biết nhưng đủ để nhận ra một người. Không đụng toAliases (giữ cùng quy tắc với comm-radar/pseudonym.py).
//   - số thẻ ngân hàng 13–19 chữ số (cho phép cách/gạch), qua kiểm tra Luhn → [SỐ THẺ]
//   - ngày sinh / năm sinh đứng sau từ khoá (ngày sinh, sinh ngày, NS, DOB…) hoặc trong khoá JSON birth_date/dob… → [NGÀY SINH]
//   - mã bệnh nhân, số hồ sơ, mã/số thẻ BHYT sau từ khoá; số thẻ BHYT dạng 2 chữ + 13 số đứng riêng → [MÃ Y TẾ]
//   - biển số xe Việt Nam (51F-123.45, 30A12345, 29-B1 123.45) → [BIỂN SỐ]
// Chưa che được: địa chỉ nhà và tên người không có trong bảng bí danh (cần model chạy trên máy, xem kế hoạch 3c bước 3).
const W = "[\\p{L}\\p{N}_]";
const B0 = `(?<!${W})`;
const B1 = `(?!${W})`;
const GAP = "(?:\\s*(?:là|la|:|#|\\.|-|=)\\s*)*\\s*";

const CARD = /(?<![\p{L}\p{N}_])\d(?:[ -]?\d){12,18}(?![\p{L}\p{N}_])/gu;

const DATE = "(?:\\d{1,2}\\s*[/.\\-]\\s*\\d{1,2}\\s*[/.\\-]\\s*\\d{2,4}|\\d{4}-\\d{1,2}-\\d{1,2}|(?:19|20)\\d{2})";
const DOB_KW =
  "(?:ngày\\s*sinh|ngay\\s*sinh|năm\\s*sinh|nam\\s*sinh|sinh\\s*ngày|sinh\\s*ngay|sinh\\s*năm|sinh\\s*nam|sinh\\s*nhật|" +
  "sinh\\s*nhat|date\\s*of\\s*birth|birth\\s*date|birthday|dob|NS|(?<!phát\\s)(?<!phat\\s)sinh)";
const DOB = new RegExp(`(${B0}${DOB_KW}${GAP})(${DATE})(?![\\d])`, "giu");

const MED_KW =
  "(?:mã\\s*(?:số\\s*)?(?:bn|bệnh\\s*nhân|benh\\s*nhan|người\\s*bệnh|nguoi\\s*benh|y\\s*tế|y\\s*te|hồ\\s*sơ|ho\\s*so|bhyt)|" +
  "ma\\s*(?:so\\s*)?(?:bn|benh\\s*nhan|nguoi\\s*benh|y\\s*te|ho\\s*so|bhyt)|số\\s*(?:hồ\\s*sơ|bhyt|thẻ\\s*bhyt)|" +
  "so\\s*(?:ho\\s*so|bhyt|the\\s*bhyt)|thẻ\\s*bhyt|the\\s*bhyt|bhyt|pid|mrn|patient\\s*id)";
const MED = new RegExp(`(${B0}${MED_KW}${GAP})([A-Z0-9][A-Z0-9.\\-/]{2,}[A-Z0-9])(?!${W})`, "giu");
const BHYT = /(?<![\p{L}\p{N}_])[A-Z]{2}\d{13}(?![\p{L}\p{N}_])/gu;

const PLATE = /(?<![\p{L}\p{N}_])\d{2}\s?-?\s?[A-Z]{1,2}\d?\s?-?\s?\d{3}\.?\d{2}(?![\p{L}\p{N}_])/gu;

// Khoá JSON (trong chuỗi kết quả tool, kể cả JSON lồng trong chuỗi có \", hoặc khoá đối tượng khi mapPayload truyền vào).
// Ngày sinh: mọi khoá có "birth" (birth, birthDate, insured_birth…), dob, ngay_sinh, nam_sinh, sinh_nhat.
const DOB_KEY_SRC = "[A-Za-z_]*birth[A-Za-z_]*|dob|date_?of_?birth|ngay_?sinh|nam_?sinh|sinh_?nhat";
const MED_KEY_SRC = "patient_?id|patient_?code|mrn|ma_?bn|ma_?benh_?nhan|ma_?ho_?so|so_?ho_?so|bhyt|so_?bhyt|ma_?the_?bhyt|insurance_?card";
export const DOB_KEY = new RegExp(`^(?:${DOB_KEY_SRC})$`, "i");
export const MED_KEY = new RegExp(`^(?:${MED_KEY_SRC})$`, "i");
const jsonKey = (src) => new RegExp(`(\\\\?"(?:${src})\\\\?"\\s*:\\s*\\\\?")([^"\\\\]*)(\\\\?")`, "gi");
const JSON_DOB = jsonKey(DOB_KEY_SRC);
const JSON_MED = jsonKey(MED_KEY_SRC);

export function luhn(numberText) {
  const d = numberText.replace(/\D/g, "");
  if (d.length < 13 || d.length > 19 || /^(\d)\1+$/.test(d)) return false;
  let sum = 0;
  for (let i = 0; i < d.length; i += 1) {
    let n = d.charCodeAt(d.length - 1 - i) - 48;
    if (i % 2 === 1) {
      n *= 2;
      if (n > 9) n -= 9;
    }
    sum += n;
  }
  return sum % 10 === 0;
}

export function maskSensitive(text) {
  if (typeof text !== "string" || !text) return text;
  let t = text;
  t = t.replace(JSON_DOB, (_m, a, v, z) => (v ? `${a}[NGÀY SINH]${z}` : _m));
  t = t.replace(JSON_MED, (_m, a, v, z) => (v ? `${a}[MÃ Y TẾ]${z}` : _m));
  t = t.replace(CARD, (m) => (luhn(m) ? "[SỐ THẺ]" : m));
  t = t.replace(DOB, (_m, kw) => `${kw}[NGÀY SINH]`);
  t = t.replace(MED, (m, kw, code) => (/\d/.test(code) ? `${kw}[MÃ Y TẾ]` : m));
  t = t.replace(BHYT, "[MÃ Y TẾ]");
  t = t.replace(PLATE, "[BIỂN SỐ]");
  return t;
}

// Giá trị nằm dưới khoá ngày sinh / mã y tế (kết quả tool dạng đối tượng): che cả giá trị.
export function maskByKey(key, text) {
  if (typeof text !== "string" || !text || !key) return null;
  if (DOB_KEY.test(key)) return "[NGÀY SINH]";
  if (MED_KEY.test(key)) return "[MÃ Y TẾ]";
  return null;
}
