// 명리단도 斷道 — Google Apps Script 메일 발송 웹앱 (HTTPS 443 · 무료)
// 배포: https://script.google.com → 새 프로젝트 → 코드 붙여넣기 → 배포 → 새 배포 → 웹 앱
// 실행 사용자: 나(wonyong1376@gmail.com) / 액세스 권한: 모든 사용자
// ⚠️ 배포 전 아래 TOKEN을 본인이 정한 비밀 문자열로 바꾸세요! (Script Properties에 GAS_MAIL_TOKEN으로 넣어도 됩니다)

const TOKEN = PropertiesService.getScriptProperties().getProperty('GAS_MAIL_TOKEN') || '여기에_비밀토큰_입력';

function doPost(e) {
  try {
    const data = JSON.parse(e.postData.contents || '{}');
    if (!TOKEN || TOKEN === '여기에_비밀토큰_입력' || data.token !== TOKEN) {
      return jsonOut({ ok: false, error: 'unauthorized' });
    }
    const attachments = (data.attachments || []).map(function (a) {
      const bytes = Utilities.base64Decode(a.base64);
      return Utilities.newBlob(bytes, a.contentType || 'application/pdf', a.filename || 'report.pdf');
    });
    const opts = {
      htmlBody: data.html || '',
      name: data.name || '명리단도 斷道',
      attachments: attachments,
    };
    if (data.replyTo) opts.replyTo = data.replyTo;
    if (data.bcc) opts.bcc = data.bcc;

    GmailApp.sendEmail(data.to, data.subject || '[명리단도] 사주 해석집', data.text || '', opts);
    return jsonOut({ ok: true, id: 'gas-' + new Date().getTime() });
  } catch (err) {
    return jsonOut({ ok: false, error: String(err) });
  }
}

function doGet() {
  return jsonOut({ ok: true, service: 'myeonglidando-gas-mailer' });
}

function jsonOut(obj) {
  return ContentService
    .createTextOutput(JSON.stringify(obj))
    .setMimeType(ContentService.MimeType.JSON);
}
