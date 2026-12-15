/*
 * Exports of the savings calculator for the static website (no server):
 *   DataNautROIExport.xlsx(est, text)  -> Blob with a real .xlsx workbook
 *   DataNautROIExport.print(est, text) -> printable report (browser "Save as PDF")
 *
 * `est` comes from DataNautROI.estimate(), `text` from landing.roi.export_text().
 * The layout follows landing/roi.py (to_xlsx / to_pdf).
 */
(function (root) {
  'use strict';

  // ------------------------------------------------------------ helpers
  function esc(s) {
    return String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
  }
  function group(n) { return Math.round(n).toString().replace(/\B(?=(\d{3})+(?!\d))/g, ' '); }
  function eur(n) { return '€ ' + group(n); }
  function today() {
    var d = new Date(), p = function (x) { return (x < 10 ? '0' : '') + x; };
    return p(d.getDate()) + '.' + p(d.getMonth() + 1) + '.' + d.getFullYear();
  }
  function pct(x, lang) {
    var s = (x * 100).toFixed(1) + '%';
    return lang && lang.indexOf('en') !== 0 ? s.replace('.', ',') : s;
  }
  function rows(est, t) {
    var out = [];
    Object.keys(t.categories).forEach(function (k) {
      out.push([t.unused.replace('%(category)s', t.categories[k]), est.unused[k]]);
    });
    out.push([t.dup, est.duplicates], [t.over, est.overbilling]);
    return out;
  }

  // ------------------------------------------------------------ zip (stored, no compression)
  var CRC = (function () {
    var table = new Uint32Array(256);
    for (var n = 0; n < 256; n++) {
      var c = n;
      for (var k = 0; k < 8; k++) c = c & 1 ? 0xEDB88320 ^ (c >>> 1) : c >>> 1;
      table[n] = c >>> 0;
    }
    return table;
  })();
  function crc32(bytes) {
    var c = 0xFFFFFFFF;
    for (var i = 0; i < bytes.length; i++) c = CRC[(c ^ bytes[i]) & 0xFF] ^ (c >>> 8);
    return (c ^ 0xFFFFFFFF) >>> 0;
  }
  function zip(files) {
    var enc = new TextEncoder(), parts = [], central = [], offset = 0;
    var now = new Date();
    var time = (now.getHours() << 11) | (now.getMinutes() << 5) | (now.getSeconds() >> 1);
    var date = ((now.getFullYear() - 1980) << 9) | ((now.getMonth() + 1) << 5) | now.getDate();
    files.forEach(function (f) {
      var name = enc.encode(f[0]), data = enc.encode(f[1]), crc = crc32(data);
      var head = new DataView(new ArrayBuffer(30));
      head.setUint32(0, 0x04034b50, true); head.setUint16(4, 20, true); head.setUint16(6, 0x0800, true);
      head.setUint16(8, 0, true); head.setUint16(10, time, true); head.setUint16(12, date, true);
      head.setUint32(14, crc, true); head.setUint32(18, data.length, true); head.setUint32(22, data.length, true);
      head.setUint16(26, name.length, true); head.setUint16(28, 0, true);
      parts.push(new Uint8Array(head.buffer), name, data);
      var cd = new DataView(new ArrayBuffer(46));
      cd.setUint32(0, 0x02014b50, true); cd.setUint16(4, 20, true); cd.setUint16(6, 20, true); cd.setUint16(8, 0x0800, true);
      cd.setUint16(10, 0, true); cd.setUint16(12, time, true); cd.setUint16(14, date, true);
      cd.setUint32(16, crc, true); cd.setUint32(20, data.length, true); cd.setUint32(24, data.length, true);
      cd.setUint16(28, name.length, true); cd.setUint32(42, offset, true);
      central.push(new Uint8Array(cd.buffer), name);
      offset += 30 + name.length + data.length;
    });
    var cdSize = central.reduce(function (a, b) { return a + b.length; }, 0);
    var end = new DataView(new ArrayBuffer(22));
    end.setUint32(0, 0x06054b50, true); end.setUint16(8, files.length, true); end.setUint16(10, files.length, true);
    end.setUint32(12, cdSize, true); end.setUint32(16, offset, true);
    return new Blob(parts.concat(central, [new Uint8Array(end.buffer)]),
      { type: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet' });
  }

  // ------------------------------------------------------------ xlsx
  // cell styles (index into cellXfs below)
  var S = { text: 0, bold: 1, money: 2, moneyBold: 3, pct: 4, int: 5, head: 6, title: 7, wrap: 8 };
  var STYLES =
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>' +
    '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">' +
    '<numFmts count="2"><numFmt numFmtId="164" formatCode="#,##0 &quot;€&quot;"/><numFmt numFmtId="165" formatCode="0.0%"/></numFmts>' +
    '<fonts count="4"><font><sz val="11"/><name val="Calibri"/></font><font><b/><sz val="11"/><name val="Calibri"/></font>' +
    '<font><b/><sz val="11"/><color rgb="FFFFFFFF"/><name val="Calibri"/></font><font><b/><sz val="14"/><name val="Calibri"/></font></fonts>' +
    '<fills count="3"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill>' +
    '<fill><patternFill patternType="solid"><fgColor rgb="FF121212"/><bgColor indexed="64"/></patternFill></fill></fills>' +
    '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>' +
    '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>' +
    '<cellXfs count="9">' +
    '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>' +
    '<xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1"/>' +
    '<xf numFmtId="164" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>' +
    '<xf numFmtId="164" fontId="1" fillId="0" borderId="0" xfId="0" applyNumberFormat="1" applyFont="1"/>' +
    '<xf numFmtId="165" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>' +
    '<xf numFmtId="3" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>' +
    '<xf numFmtId="0" fontId="2" fillId="2" borderId="0" xfId="0" applyFont="1" applyFill="1"/>' +
    '<xf numFmtId="0" fontId="3" fillId="0" borderId="0" xfId="0" applyFont="1"/>' +
    '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0" applyAlignment="1"><alignment wrapText="1" vertical="top"/></xf>' +
    '</cellXfs><cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles></styleSheet>';

  function xlsx(est, t) {
    var r = 0, out = [], merges = [], heights = {};
    function str(ref, v, s) { return '<c r="' + ref + '" t="inlineStr"' + (s ? ' s="' + s + '"' : '') + '><is><t xml:space="preserve">' + esc(v) + '</t></is></c>'; }
    function numc(ref, v, s) { return '<c r="' + ref + '"' + (s ? ' s="' + s + '"' : '') + '><v>' + v + '</v></c>'; }
    function row(cells) { r += 1; out.push({ r: r, cells: cells.join('') }); }
    function blank(n) { r += n; }
    function header(title) { row([str('A' + (r + 1), title, S.head), '<c r="B' + (r + 1) + '" s="' + S.head + '"/>']); }
    function line(label, value, style, strong) {
      row([str('A' + (r + 1), label, strong ? S.bold : 0), numc('B' + (r + 1), value, style)]);
    }

    row([str('A1', t.title, S.title)]);
    row([str('A2', est.company + ' · ' + today())]);
    blank(1);

    header(t.annual_spend);
    Object.keys(t.categories).forEach(function (k) { line(t.categories[k], est.spend[k], S.money); });
    line(t.total, est.total_spend, S.moneyBold, true);
    line(t.employees, est.employees, S.int);
    row([str('A' + (r + 1), t.tracking), str('B' + (r + 1), t.methods[est.method])]);
    blank(1);

    header(t.leaks);
    rows(est, t).forEach(function (x) { line(x[0], Math.round(x[1]), S.money); });
    line(t.exposure, Math.round(est.exposure), S.moneyBold, true);
    line(t.share, est.share, S.pct);
    blank(1);

    header(t.recoverable);
    ['conservative', 'target', 'optimistic'].forEach(function (k) {
      line(t.scenarios[k], Math.round(est.scenarios[k]), k === 'target' ? S.moneyBold : S.money, k === 'target');
    });
    if (est.employees) line(t.per_employee, Math.round(est.per_employee), S.money);
    blank(1);

    header(t.assumptions_title);
    (t.assumptions[est.method] || []).forEach(function (text) {
      row([str('A' + (r + 1), text, S.wrap)]);
      merges.push('A' + r + ':B' + r);
      heights[r] = 30;
    });

    var sheet =
      '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>' +
      '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">' +
      '<sheetViews><sheetView workbookViewId="0" showGridLines="0"/></sheetViews>' +
      '<cols><col min="1" max="1" width="62" customWidth="1"/><col min="2" max="2" width="18" customWidth="1"/></cols>' +
      '<sheetData>' + out.map(function (x) {
        return '<row r="' + x.r + '"' + (heights[x.r] ? ' ht="' + heights[x.r] + '" customHeight="1"' : '') + '>' + x.cells + '</row>';
      }).join('') + '</sheetData>' +
      (merges.length ? '<mergeCells count="' + merges.length + '">' + merges.map(function (m) { return '<mergeCell ref="' + m + '"/>'; }).join('') + '</mergeCells>' : '') +
      '</worksheet>';

    return zip([
      ['[Content_Types].xml',
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>' +
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">' +
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>' +
        '<Default Extension="xml" ContentType="application/xml"/>' +
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>' +
        '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>' +
        '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>' +
        '</Types>'],
      ['_rels/.rels',
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>' +
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">' +
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>' +
        '</Relationships>'],
      ['xl/workbook.xml',
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>' +
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">' +
        '<sheets><sheet name="' + esc(t.sheet) + '" sheetId="1" r:id="rId1"/></sheets></workbook>'],
      ['xl/_rels/workbook.xml.rels',
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>' +
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">' +
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>' +
        '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>' +
        '</Relationships>'],
      ['xl/styles.xml', STYLES],
      ['xl/worksheets/sheet1.xml', sheet]
    ]);
  }

  // ------------------------------------------------------------ printable report (PDF via the print dialog)
  var PRINT_CSS =
    '#roiPrint{display:none}' +
    '@media print{body>*:not(#roiPrint){display:none!important}#roiPrint{display:block;color:#121212;font:10pt/1.45 system-ui,Arial,sans-serif}' +
    '@page{size:A4;margin:20mm}' +
    '#roiPrint .rp-brand{font-weight:700;font-size:11pt;display:flex;align-items:center;gap:6px}' +
    '#roiPrint .rp-brand i{display:inline-block;width:9px;height:9px;background:#e3120b}' +
    '#roiPrint h1{font-size:20pt;margin:16px 0 4px}' +
    '#roiPrint .rp-sub{color:#5f6368;margin:0 0 18px}' +
    '#roiPrint .rp-box{background:#121212!important;color:#fff;border-left:8px solid #e3120b;padding:14px 18px;-webkit-print-color-adjust:exact;print-color-adjust:exact}' +
    '#roiPrint .rp-box p{margin:0;color:#c9ccd0}#roiPrint .rp-box strong{display:block;font-size:22pt;color:#fff;margin:4px 0}' +
    '#roiPrint h2{font-size:12pt;margin:20px 0 6px}' +
    '#roiPrint table{width:100%;border-collapse:collapse}#roiPrint td{padding:5px 0;border-bottom:.5pt solid #e2e4e7}' +
    '#roiPrint td:last-child{text-align:right;white-space:nowrap}#roiPrint tr.b td{font-weight:700}' +
    '#roiPrint ul{color:#5f6368;padding-left:14px;font-size:9pt}#roiPrint .rp-foot{color:#5f6368;font-size:8pt;margin-top:24px}}';

  function print(est, t, lang) {
    if (!document.getElementById('roiPrintCss')) {
      var st = document.createElement('style'); st.id = 'roiPrintCss'; st.textContent = PRINT_CSS;
      document.head.appendChild(st);
    }
    var box = document.getElementById('roiPrint');
    if (!box) { box = document.createElement('div'); box.id = 'roiPrint'; document.body.appendChild(box); }
    function table(list) {
      return '<table>' + list.map(function (x) {
        return '<tr' + (x[2] ? ' class="b"' : '') + '><td>' + esc(x[0]) + '</td><td>' + esc(x[1]) + '</td></tr>';
      }).join('') + '</table>';
    }
    var spend = Object.keys(t.categories).map(function (k) { return [t.categories[k], eur(est.spend[k])]; });
    spend.push([t.total, eur(est.total_spend), true]);
    var leaks = rows(est, t).map(function (x) { return [x[0], eur(x[1])]; });
    leaks.push([t.exposure, eur(est.exposure), true]);
    var sc = ['conservative', 'target', 'optimistic'].map(function (k) { return [t.scenarios[k], eur(est.scenarios[k]), k === 'target']; });
    if (est.employees) sc.push([t.per_employee, eur(est.per_employee)]);
    box.innerHTML =
      '<div class="rp-brand"><i></i>DataNaut</div>' +
      '<h1>' + esc(t.pdf_title) + '</h1>' +
      '<p class="rp-sub">' + esc(est.company) + ' · ' + today() + '</p>' +
      '<div class="rp-box"><p>' + esc(t.recoverable_target) + '</p><strong>' + esc(eur(est.target)) + '</strong>' +
      '<p>' + esc(t.exposure_line.replace('%(amount)s', eur(est.exposure)).replace('%(share)s', pct(est.share, lang))) + '</p></div>' +
      '<h2>' + esc(t.annual_spend) + '</h2>' + table(spend) +
      '<h2>' + esc(t.leaks) + '</h2>' + table(leaks) +
      '<h2>' + esc(t.recoverable) + '</h2>' + table(sc) +
      '<h2>' + esc(t.assumptions_title) + '</h2><ul>' +
      (t.assumptions[est.method] || []).map(function (a) { return '<li>' + esc(a) + '</li>'; }).join('') + '</ul>' +
      '<p class="rp-foot">DataNaut · ' + esc(t.contact) + '</p>';
    var title = document.title;
    document.title = 'datanaut-savings-' + new Date().toISOString().slice(0, 10);
    window.print();
    document.title = title;
  }

  root.DataNautROIExport = { xlsx: xlsx, print: print };
})(typeof self !== 'undefined' ? self : this);
