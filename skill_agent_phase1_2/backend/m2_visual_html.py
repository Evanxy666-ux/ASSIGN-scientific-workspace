"""Offline Chinese scientific-summary HTML, rendered from a validated frozen report model."""
import base64
import re
from html import escape

_STYLES = """:root {
  color-scheme: light;
  --ink: #173844;
  --accent: #236a88;
  --ochre: #c78526;
  --secondary: #435b64;
  --rule: #c5d3d6;
  --tint: #edf4f4;
}
* { box-sizing: border-box; }
body {
  margin: 0;
  background: #eef1f1;
  color: var(--ink);
  font: 16px/1.65 DengXian, "Microsoft YaHei", "PingFang SC", "Noto Sans CJK SC", sans-serif;
  overflow-wrap: break-word;
  font-variant-numeric: tabular-nums;
}
main { display: grid; gap: 24px; margin: 28px auto; padding: 0 16px; max-width: 860px; }
.sheet { background: white; padding: 40px clamp(24px, 6vw, 60px) 28px; border: 1px solid var(--rule); }
.masthead, .folio { display: flex; align-items: baseline; justify-content: space-between; gap: 12px; }
.masthead { padding-bottom: 11px; border-bottom: 2px solid var(--ink); font-size: 13px; color: var(--secondary); }
.masthead strong { color: var(--ink); letter-spacing: .095em; font: 700 14px/1.35 Arial, sans-serif; }
.masthead .kind { padding-left: 11px; margin-left: 11px; border-left: 1px solid var(--rule); }
.folio { border-top: 1px solid var(--rule); padding-top: 9px; margin-top: 26px; font-size: 12px; color: var(--secondary); }
.folio code { font: 12px/1.3 Consolas, monospace; }
h1, h2, h3, h4, p, dl, figure { margin: 0; }
h1 { margin: 27px 0 11px; max-width: 21em; font-size: clamp(26px, 4.1vw, 37px); line-height: 1.32; letter-spacing: -.035em; }
h2 { margin: 25px 0 8px; font-size: 28px; line-height: 1.3; }
h3 { margin: 23px 0 10px; font-size: 18px; line-height: 1.45; }
h4 { font-size: 17px; line-height: 1.5; }
.source-line, .intro, .subline { color: var(--secondary); }
.source-line { font-size: 15px; }
.affinity { margin: 22px 0 0; padding: 19px 23px 20px; border-left: 4px solid var(--accent); background: var(--tint); }
.affinity .measure-name { font-weight: 700; }
.affinity .value { margin: 5px 0 2px; color: var(--accent); font: 700 52px/1.1 Arial, sans-serif; letter-spacing: -.045em; white-space: nowrap; }
.affinity .unit { font-size: 22px; font-weight: 400; letter-spacing: 0; }
.affinity .subline { font-size: 15px; }
.label-line { display: flex; flex-wrap: wrap; align-items: baseline; gap: .2em 1.15em; }
.label-line > span, .inline-token { white-space: nowrap; }
.findings p + p { margin-top: 8px; }
.metrics, .compare-stat { display: grid; grid-template-columns: repeat(3,minmax(0,1fr)); border-top: 1px solid var(--rule); border-bottom: 1px solid var(--rule); padding: 13px 0; }
.metrics > div, .compare-stat > div { padding: 0 14px; border-left: 1px solid var(--rule); }
.metrics > div:first-child, .compare-stat > div:first-child { padding-left: 0; border: none; }
dt { color: var(--secondary); font-size: 14px; }
dd { margin: 2px 0 0; font: 700 24px/1.4 Arial, DengXian, "Microsoft YaHei", sans-serif; }
dd + dd { color: var(--secondary); font: 14px/1.5 DengXian, "Microsoft YaHei", sans-serif; }
.frame-grid { display: grid; grid-template-columns: repeat(2,minmax(0,1fr)); gap: 16px; margin: 18px 0 11px; }
.panel { min-width: 0; border-top: 2px solid var(--accent); padding-top: 8px; }
.panel img { display: block; background: white; width: 100%; height: clamp(180px,30vw,250px); object-fit: contain; margin-top: 9px; }
.fit { color: var(--secondary); margin-top: 3px; font-size: 15px; }
.legend { display: flex; flex-wrap: wrap; gap: 4px 18px; margin: 12px 0; padding: 9px 0; border-block: 1px solid var(--rule); font-size: 14px; }
.legend b { display: inline-block; width: .9em; height: .9em; margin-right: .4em; vertical-align: -.04em; border: 1px solid rgba(0,0,0,.12); }
.legend .ref { background: var(--ochre); }
.legend .native { background: var(--accent); }
figcaption { font-size: 15px; line-height: 1.68; }
.compare-stat { margin-top: 18px; border-top: 2px solid var(--accent); }
.compare-stat dd { color: var(--accent); font-size: 29px; }
.subline { margin-top: 6px; }
table { border-collapse: collapse; width: 100%; }
caption { text-align: left; font-size: 18px; font-weight: 700; margin: 21px 0 8px; }
th, td { padding: 8px 9px; text-align: right; border-bottom: 1px solid var(--rule); }
th:first-child, td:first-child { text-align: left; }
thead { display: table-header-group; background: #f2f5f5; color: var(--secondary); }
thead th { font-size: 14px; }
tbody th { font-weight: 400; }
tr.key { background: var(--tint); }
tr.key th, tr.key td { font-weight: 700; }
.method { margin-top: 18px; border-top: 2px solid var(--ink); padding-top: 10px; }
.method h3 { margin: 0 0 6px; }
.method p { margin: 4px 0; }
.method strong { color: var(--accent); }
@media (max-width: 550px) {
  main { margin: 0; padding: 0; gap: 8px; }
  .sheet { padding: 20px 16px; border: none; }
  .masthead, .folio { font-size: 12px; }
  .metrics, .compare-stat { gap: 6px; }
  .metrics > div, .compare-stat > div { padding: 0 6px; }
  .metrics dd { font-size: 19px; }
  .metrics dd + dd { font-size: 13px; }
  .compare-stat dd { font-size: 23px; }
  .frame-grid { grid-template-columns: 1fr; }
  .panel img { height: 245px; }
  table { table-layout: fixed; }
  th, td { padding: 6px 3px; font-size: 14px; }
  thead th { font-size: 12px; }
}
@page { size: A4 portrait; margin: 0; }
@media print {
  html, body, main { display: block; background: white; margin: 0; padding: 0; max-width: none; }
  body { font-size: 11pt; }
  .sheet {
    display: flex; flex-direction: column; width: 210mm; min-height: 296mm;
    padding: 13mm 18mm 11mm; border: none; break-after: page;
    -webkit-print-color-adjust: exact; print-color-adjust: exact;
  }
  .sheet:last-child { break-after: auto; }
  .folio { margin-top: auto; font-size: 9pt; padding-top: 2mm; }
  .masthead { font-size: 10pt; padding-bottom: 2mm; }
  h1 { margin-top: 8mm; font-size: 24pt; }
  h2 { font-size: 21pt; }
  h3, caption { font-size: 14pt; }
  .source-line, .intro, .subline, figcaption { font-size: 11pt; }
  .frame-grid { grid-template-columns: repeat(2,minmax(0,1fr)); }
  .panel img { height: 68mm; }
  figure, tr, .affinity, .compare-stat, .method { break-inside: avoid; }
  .method { margin-bottom: 4mm; }
  dt, .legend, .fit, thead th, .metrics dd + dd { font-size: 10pt; }
}
"""


def _text(value):
    return escape(str(value), quote=True)


def _page(body, accession, snapshot_sha256, number):
    return f"""<article class="sheet" aria-labelledby="heading-{number}">
<header class="masthead"><span><strong>ASSIGN</strong><span class="kind">科研摘要</span></span>
<span>{_text(accession)}</span></header>
{body}
<footer class="folio"><span>科研快照 <code>{_text(snapshot_sha256[:12])}</code></span>
<span>{number} / 3</span></footer></article>"""


def _metric(label, value, scope):
    return (f'<div><dt>{_text(label)}</dt><dd>{_text(value)}</dd>'
            f'<dd>{_text(scope)}</dd></div>')


def _finding_text(sentence):
    parts = re.split(r'(Seed \d+|Run 级|\d+(?:\.\d+)? (?:nM|Å))', sentence)
    return ''.join(f'<span class="inline-token">{_text(part)}</span>' if index % 2
                   else _text(part) for index, part in enumerate(parts))


def _overview(doc):
    first, separator, rest = doc['title'].partition('与实验参考')
    title = _text(first.rstrip())
    if separator:
        title += '<br>' + _text(separator + rest)
    findings = ''.join(f'<p>{_finding_text(sentence)}</p>' for sentence in doc['findings'])
    metrics = ''.join([
        _metric('结合概率', doc['probability'], 'Run 级模型输出'),
        _metric('结构置信度', doc['confidence'], '结构阶段 · confidence_score'),
        _metric('配体 iPTM', doc['ligand_iptm'], '结构阶段 · 配体界面'),
    ])
    return f"""<h1 id="heading-1">{title}</h1>
<p class="source-line label-line"><span>{_text(doc['species'])}{_text(doc['target'])} · {_text(doc['accession'])}</span>
<span>{_text(doc['construct_label'])}</span><span>候选 {_text(doc['candidate'])} · Boltz-2 预测构象</span>
<span>实验参考 {_text(doc['reference'])}</span></p>
<section class="affinity" aria-label="Run 级模型预测 IC50-like">
<p class="measure-name">模型预测 IC50-like</p>
<p class="value">{_text(doc['ic50'])} <span class="unit">nM</span></p>
<p class="subline label-line"><span>Run 级亲和力</span><span>Seed {_text(doc['seed'])}</span>
<span>有效 Seed 数 {_text(doc['seed_count'])}</span></p></section>
<section><h3>核心发现</h3><div class="findings">{findings}</div></section>
<section><h3>模型输出</h3><dl class="metrics">{metrics}</dl></section>"""


def _frame(doc, images, mode, label, alt):
    frame = doc['frames'][mode]
    image = base64.b64encode(images[mode]).decode('ascii')
    return f"""<div class="panel" data-frame-id="{_text(frame['id'])}"
data-figure-id="{_text(frame['figure_id'])}"><h4>{_text(label)}</h4>
<img src="data:image/png;base64,{image}" alt="{_text(alt)}">
<p class="fit">受体拟合　<b>{_text(frame['ca'])} 个 Cα</b> / <b>{_text(frame['rmsd'])} Å</b></p></div>"""


def _structures(doc, images):
    reference = doc['reference']
    candidate = doc['candidate']
    panels = (
        _frame(doc, images, 'GLOBAL', 'A　GLOBAL 全局拟合',
               f'{reference} 实验受体及两种配体的全局视图，完整可见结构等比呈现')
        + _frame(doc, images, 'POCKET', 'B　POCKET 口袋拟合',
                 f'{reference} 实验受体口袋、实验配体与 {candidate} 预测配体的位置特写')
    )
    return f"""<h2 id="heading-2">受体拟合与配体位置</h2>
<p class="intro label-line"><span>实验参考 {_text(reference)}</span>
<span>候选 {_text(candidate)} · Seed {_text(doc['seed'])}</span></p>
<figure><div class="frame-grid">{panels}</div>
<div class="legend" aria-label="图中对象与配色">
<span><b class="ref" aria-hidden="true"></b>实验受体与实验配体碳</span>
<span><b class="native" aria-hidden="true"></b>{_text(candidate)} 配体碳</span>
<span>其他配体原子按元素着色</span></div>
<figcaption>{_text(doc['caption'])}</figcaption></figure>"""


def _contacts(doc):
    primary = next(row for row in doc['thresholds'] if float(row['cutoff']) == 4.0)
    stats = (
        f"<div><dt>共有 / 并集</dt><dd>{_text(primary['intersection'])} / {_text(primary['union'])}</dd></div>"
        f"<div><dt>距离 Jaccard</dt><dd>{_text(primary['jaccard'])}</dd></div>"
        f"<div><dt>共同可判定位点</dt><dd>{_text(primary['domain'])}</dd></div>"
    )
    rows = []
    for record in doc['thresholds']:
        css = ' class="key"' if record is primary else ''
        cells = ''.join(f'<td>{_text(record[field])}</td>'
                        for field in ('domain', 'intersection', 'union', 'jaccard'))
        rows.append(f'<tr{css}><th scope="row">{_text(record["cutoff"])} Å</th>{cells}</tr>')
    return f"""<h2 id="heading-3">残基接触与相互作用</h2>
<p class="intro">{_text(doc['candidate'])} 预测构象与 {_text(doc['reference'])} 实验构象的受体残基接触比较</p>
<h3>4.0 Å 重原子距离接触</h3><dl class="compare-stat">{stats}</dl>
<table><caption>四档重原子距离阈值</caption><thead><tr><th scope="col">阈值</th>
<th scope="col">共同可判定位点</th><th scope="col">交集</th><th scope="col">并集</th>
<th scope="col">Jaccard</th></tr></thead><tbody>{''.join(rows)}</tbody></table>
<p class="subline">4.0 Å 时，共有 {_text(primary['intersection'])} 个接触位点，
预测侧独有 {_text(doc['native_only'])} 个，实验侧独有 {_text(doc['reference_only'])} 个。</p>
<section class="method"><h3>PLIP 相互作用</h3>
<p>Native 预测构象有 <strong>{_text(doc['plip_count'])} 项</strong> PLIP 相互作用记录。</p>
<p>{_text(doc['plip_limit'])}</p></section>"""


def render_visual_summary_html(doc, images) -> bytes:
    """Render the single-seed, paired native/experimental summary for offline reading."""
    sections = (_overview(doc), _structures(doc, images), _contacts(doc))
    pages = ''.join(_page(body, doc['accession'], doc['snapshot_sha256'], number)
                    for number, body in enumerate(sections, start=1))
    html = f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src data:; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>{_text(doc['title'])} · 科研摘要</title>
<style>{_STYLES}</style></head><body><main>{pages}</main></body></html>"""
    return html.encode('utf-8')
