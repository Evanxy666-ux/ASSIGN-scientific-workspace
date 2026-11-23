"""One immutable chart geometry and data contract for SVG, PNG, PDF and CSV."""
import csv
import html
import io
import json
import math
from pathlib import Path

from .contracts import digest

TEAL, GOLD, INK = '#147D83', '#B27A29', '#193747'


def numeric(value):
    if value is None or value == '':
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def chart_spec(snapshot, chart, molecule=None, endpoint=None):
    keys = {'candidates': 'candidates_18', 'contacts': 'contact_anchors_84',
            'admet': 'admet_pairs_56', 'derivatives': 'derivative_pairs_8', 'properties': 'properties_14'}
    if chart not in keys:
        raise ValueError('UNREGISTERED_CHART')
    table = snapshot['tables'][keys[chart]]
    rows = table['rows']
    if molecule:
        rows = [r for r in rows if molecule in (r.get('candidate'), r.get('id'), r.get('entity'), r.get('derivative'))]
    if endpoint:
        if chart != 'admet':
            raise ValueError('ENDPOINT_FILTER_NOT_APPLICABLE')
        rows = [r for r in rows if r['endpoint'] == endpoint]
    if chart == 'admet' and not endpoint:
        endpoint = 'Solubility_AqSolDB'
        rows = [r for r in rows if r['endpoint'] == endpoint]
    if not rows:
        raise ValueError('NO_DATA_FOR_CHART_FILTER')
    spec = {'schema_version': 'ChartSpec-2.0', 'snapshot_id': snapshot['snapshot_id'],
            'data_sha256': digest(rows), 'source_sha256': table['source']['sha256'],
            'cohort_id': snapshot['cohort_id'], 'source_class': snapshot['source_class'],
            'chart': chart, 'filters': {'molecule': molecule, 'endpoint': endpoint},
            'statistics_version': 'SOURCE_VALUES_NO_GATE_RECOMPUTATION_V1',
            'rows': rows, 'width': 1000, 'height': 560, 'marks': [],
            'limits': snapshot['limitations'], 'missing_policy': 'NOT_ZERO', 'units': 'nM', 'scale': 'log10'}
    marks = spec['marks']

    def text(x, y, label, size=13, color=INK):
        marks.append({'kind': 'text', 'x': x, 'y': y, 'text': str(label), 'size': size, 'color': color})

    def line(x1, y1, x2, y2, color='#D8E1E6'):
        marks.append({'kind': 'line', 'x1': x1, 'y1': y1, 'x2': x2, 'y2': y2, 'color': color})

    def point(x, y, color=TEAL, radius=5):
        marks.append({'kind': 'circle', 'x': x, 'y': y, 'r': radius, 'color': color})

    text(48, 34, 'ASSIGN | ' + chart.replace('_', ' ').title(), 22)
    text(48, 59, 'Historical reference | ' + snapshot['cohort_id'], 13)
    text(48, 522, 'Predictions are not experimental activity. Seeds are not biological replicates.', 12)
    text(48, 544, 'Snapshot ' + snapshot['snapshot_id'], 10)
    if chart == 'candidates':
        values = [numeric(r['predicted_IC50_nM']) for r in rows]
        valid = [v for v in values if v is not None and v > 0]
        lo, hi = math.floor(math.log10(min(valid))), math.ceil(math.log10(max(valid)))
        if hi == lo:
            hi += 1
        yvalues = [numeric(r['best_J_RES']) for r in rows]
        ymin, ymax = min(0, *(v for v in yvalues if v is not None)), max(0, *(v for v in yvalues if v is not None))
        if ymin == ymax:
            ymin, ymax = ymin - .5, ymax + .5
        spec['axis_domains'] = {'x': [lo, hi], 'y': [ymin, ymax]}
        for tick in range(lo, hi + 1):
            x = 90 + (tick - lo) / (hi - lo) * 820
            line(x, 92, x, 440)
            text(x - 12, 465, f'{10**tick:g}')
        for index in range(5):
            tick = ymin + (ymax - ymin) * index / 4
            y = 440 - (tick - ymin) / (ymax - ymin) * 340
            line(90, y, 910, y)
            text(48, y + 5, tick)
        for row in rows:
            x, y = numeric(row['predicted_IC50_nM']), numeric(row['best_J_RES'])
            if x is None or x <= 0 or y is None:
                continue
            x, y = 90 + (math.log10(x) - lo) / (hi - lo) * 820, 440 - (y - ymin) / (ymax - ymin) * 340
            point(x, y, TEAL, 5)
            text(x + 8, y - 7, row['candidate'])
        text(375, 494, 'Predicted IC50-like (nM, log scale)')
        text(48, 84, 'J_RES')
        spec['units'] = {'x': 'nM', 'y': 'J_RES (0–1)'}
    elif chart == 'contacts':
        entities = list(dict.fromkeys(r['entity'] for r in rows))
        anchors = list(dict.fromkeys(r['anchor'] for r in rows))
        for i, anchor in enumerate(anchors):
            text(170 + i * 100, 94, anchor, 12)
        for j, entity in enumerate(entities):
            text(48, 122 + j * 29, entity, 12)
            for i, anchor in enumerate(anchors):
                r = next(r for r in rows if r['entity'] == entity and r['anchor'] == anchor)
                n, denominator = numeric(r['observed_seeds']), numeric(r['denominator'])
                label = 'NA' if n is None or denominator is None else f'{n:g}/{denominator:g}'
                text(180 + i * 100, 122 + j * 29, label, 13, INK if n is None else TEAL)
        text(48, 492, 'NA = excluded / missing, not zero. Descriptive stereo cohorts retain qualification.')
        spec.update(units='observed / evaluable computational seeds', scale='counts')
    else:
        fields = {'admet': ('parent_value', 'derivative_value'), 'derivatives': ('parent_median_nM', 'derivative_median_nM'), 'properties': ('MW', 'QED')}
        a, b = fields[chart]
        # Properties use one endpoint per chart, never combine unlike units.
        if chart == 'properties':
            a = b = 'MW'
        finite = [v for r in rows for v in (numeric(r[a]), numeric(r[b])) if v is not None]
        if not finite:
            raise ValueError('NO_FINITE_CHART_VALUES')
        logarithmic = chart == 'derivatives'
        if logarithmic and any(value <= 0 for value in finite):
            raise ValueError('NONPOSITIVE_LOG_CHART_VALUE')
        scaled = [math.log10(value) for value in finite] if logarithmic else finite
        if logarithmic:
            lo, hi = math.floor(min(scaled)), math.ceil(max(scaled))
            if hi == lo:
                hi = lo + 1
        else:
            lo, hi = min(0, *scaled), max(0, *scaled)
            if hi == lo:
                lo, hi = lo - .5, hi + .5
        spec['axis_domains'] = {'x': [lo, hi]}
        spec.update(units=rows[0].get('units', 'g/mol' if chart == 'properties' else 'nM'), scale='log10' if logarithmic else 'linear')
        for tick in range(5):
            val = lo + (hi - lo) * tick / 4
            x = 220 + tick * 170
            line(x, 110, x, 450)
            text(x - 15, 470, f'{10**val if logarithmic else val:.3g}')
        for index, row in enumerate(rows):
            y = 122 + index * min(34, 320 / max(1, len(rows)))
            text(48, y + 4, row.get('id', row.get('derivative', '')), 12)
            left, right = numeric(row[a]), numeric(row[b])
            if left is None or right is None:
                text(220, y, 'MISSING')
                continue
            if logarithmic:
                left, right = math.log10(left), math.log10(right)
            x1, x2 = 220 + (left - lo) / (hi - lo) * 680, 220 + (right - lo) / (hi - lo) * 680
            invalid = chart == 'admet' and row.get('range_status') != 'VALID_RANGE'
            if not invalid:
                line(x1, y, x2, y, INK)
            point(x1, y, TEAL)
            if chart != 'properties':
                point(x2, y, GOLD)
            if invalid:
                text(905, y + 4, 'INVALID', 10)
        text(220, 495, (endpoint or a) + ' | ' + str(spec['units']) + ('' if chart == 'properties' else ' | parent teal / derivative gold'))
    spec['chart_sha256'] = digest(spec)
    return spec


def render_svg(spec):
    items = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {spec["width"]} {spec["height"]}" width="{spec["width"]}" height="{spec["height"]}" role="img">',
             '<title>' + html.escape('ASSIGN ' + spec['chart']) + '</title>',
             '<metadata>' + html.escape(json.dumps({k: v for k, v in spec.items() if k not in {'marks', 'rows'}}, ensure_ascii=False)) + '</metadata>',
             '<rect width="100%" height="100%" fill="white"/>']
    for m in spec['marks']:
        if m['kind'] == 'text':
            items.append(f'<text x="{m["x"]}" y="{m["y"]}" font-family="Segoe UI,Arial,sans-serif" font-size="{m["size"]}" fill="{m["color"]}">{html.escape(m["text"])}</text>')
        elif m['kind'] == 'line':
            items.append(f'<line x1="{m["x1"]}" y1="{m["y1"]}" x2="{m["x2"]}" y2="{m["y2"]}" stroke="{m["color"]}"/>')
        else:
            items.append(f'<circle cx="{m["x"]}" cy="{m["y"]}" r="{m["r"]}" fill="{m["color"]}"/>')
    return ('\n'.join(items) + '</svg>').encode('utf8')


def render_csv(spec):
    output = io.StringIO(newline='')
    columns = list(spec['rows'][0])
    writer = csv.writer(output)
    writer.writerow(['snapshot_id', 'data_sha256', 'source_sha256', 'filters', 'units', 'scale', 'statistics_version', 'limits'] + columns)
    for row in spec['rows']:
        writer.writerow([spec['snapshot_id'], spec['data_sha256'], spec['source_sha256'], json.dumps(spec['filters']),
                         json.dumps(spec['units']), spec['scale'], spec['statistics_version'], ' | '.join(spec['limits'])]
                        + [json.dumps(row[c], ensure_ascii=False, sort_keys=True) if isinstance(row[c], (dict, list)) else row[c] for c in columns])
    return output.getvalue().encode('utf-8-sig')


def render_png(spec):
    from PIL import Image, ImageDraw, ImageFont, PngImagePlugin
    scale = 3
    image = Image.new('RGB', (spec['width'] * scale, spec['height'] * scale), 'white')
    draw = ImageDraw.Draw(image)
    font_path = Path('C:/Windows/Fonts/segoeui.ttf')
    for m in spec['marks']:
        if m['kind'] == 'text':
            font = ImageFont.truetype(str(font_path), round(m['size'] * scale))
            draw.text((m['x'] * scale, (m['y'] - m['size']) * scale), m['text'], fill=m['color'], font=font)
        elif m['kind'] == 'line':
            draw.line((m['x1'] * scale, m['y1'] * scale, m['x2'] * scale, m['y2'] * scale), fill=m['color'], width=scale)
        else:
            draw.ellipse(tuple(v * scale for v in (m['x'] - m['r'], m['y'] - m['r'], m['x'] + m['r'], m['y'] + m['r'])), fill=m['color'])
    metadata = PngImagePlugin.PngInfo()
    metadata.add_text('ChartSpec', json.dumps({k: v for k, v in spec.items() if k not in {'marks', 'rows'}}))
    output = io.BytesIO()
    image.save(output, format='PNG', pnginfo=metadata, dpi=(300, 300))
    return output.getvalue()


def render_pdf(spec):
    from reportlab.pdfgen.canvas import Canvas
    from reportlab.lib.colors import HexColor
    output = io.BytesIO()
    canvas = Canvas(output, pagesize=(spec['width'], spec['height']), invariant=1)
    canvas.setTitle('ASSIGN ' + spec['chart'])
    canvas.setSubject(json.dumps({k: spec[k] for k in ('snapshot_id', 'data_sha256', 'filters', 'units', 'scale', 'statistics_version')}))
    height = spec['height']
    for m in spec['marks']:
        canvas.setFillColor(HexColor(m['color']))
        canvas.setStrokeColor(HexColor(m['color']))
        if m['kind'] == 'text':
            canvas.setFont('Helvetica', m['size'])
            canvas.drawString(m['x'], height - m['y'], m['text'])
        elif m['kind'] == 'line':
            canvas.line(m['x1'], height - m['y1'], m['x2'], height - m['y2'])
        else:
            canvas.circle(m['x'], height - m['y'], m['r'], stroke=0, fill=1)
    canvas.showPage()
    canvas.save()
    return output.getvalue()


RENDERERS = {'svg': render_svg, 'csv': render_csv, 'png': render_png, 'pdf': render_pdf}
