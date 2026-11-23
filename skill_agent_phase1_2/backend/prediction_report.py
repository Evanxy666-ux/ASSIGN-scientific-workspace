"""Render verified, run-scoped predictions without recalculating scientific results."""
import csv
import html
import io


def prediction_csv(summary):
    buffer = io.StringIO(newline='')
    writer = csv.writer(buffer)
    writer.writerow(['research_id','run_id','molecule_id','target_accession','seed','predicted_ic50_like_nm',
                     'predicted_binder_probability','median_predicted_ic50_like_nm','min_nm','max_nm',
                     'plip_contact_events','canonical_residue_count','selected_sample_index','affinity_source_sha256'])
    for mol in summary['molecules']:
        for seed in mol['seeds']:
            affinity = seed.get('affinity_evidence') or {}
            row = [summary['research_id'],summary['run_id'],mol['molecule_id'],mol['target_accession'],
                   seed['seed'],seed['predicted_nm'],seed.get('predicted_binder_probability'),
                   mol['predicted_median_nm'],*mol['predicted_range_nm'],seed['contact_events'],seed['canonical_residues'],
                   affinity.get('selected_sample_index'),affinity.get('source',{}).get('sha256')]
            writer.writerow([("'"+v if isinstance(v,str) and v.startswith(('=', '+', '-', '@', '\t', '\r')) else v) for v in row])
    return buffer.getvalue().encode('utf-8-sig')


def render_report(summary, locale, kind, snapshot):
    if kind == 'csv':
        return prediction_csv(summary)
    en = locale == 'en'
    title = 'Three-seed prediction report' if en else '三 Seed 预测报告'
    note = ('Binder probability is a unitless model estimate. The IC50-like range describes variation across model seeds. '
            'These predictions do not establish experimental activity or receptor function.' if en else
            '预测结合概率是无单位的模型估计。预测 IC50-like 的范围反映三个随机 Seed 之间的差异。实验活性和受体功能仍需独立证据。')
    summary_headers = (['Molecule','Target','Median (nM)','Range (nM)','Consensus residues','Jaccard'] if en else
                       ['分子','靶点','预测中位数（nM）','预测范围（nM）','共识残基','Jaccard'])
    seed_headers = (['Molecule','Target','Seed','Predicted IC50-like (nM)','Predicted binder probability','PLIP events','Distinct residues'] if en else
                    ['分子','靶点','Seed','预测 IC50-like（nM）','预测结合概率','PLIP 接触事件','不同残基数'])
    unavailable = 'Unavailable' if en else '暂无合格数据'
    summary_rows, seed_rows = [], []
    for mol in summary['molecules']:
        ids = [mol['molecule_id'],mol['target_accession']]
        contacts = (', '.join(map(str,mol['consensus_residues'])) or ('None' if en else '未观察到')) if mol['common_coverage'] else unavailable
        summary_rows.append([*ids,mol['predicted_median_nm'],' – '.join(map(str,mol['predicted_range_nm'])),
                             contacts,mol['jaccard'] if mol.get('jaccard') is not None else unavailable])
        for seed in mol['seeds']:
            probability = seed.get('predicted_binder_probability')
            seed_rows.append([*ids,seed['seed'],seed['predicted_nm'],probability if probability is not None else unavailable,
                              seed['contact_events'],seed['canonical_residues']])
    tables = [(summary_headers,summary_rows),(seed_headers,seed_rows)]
    if kind == 'pdf':
        from .portfolio_reports import report_pdf
        return report_pdf(title,note,tables,locale,snapshot)
    parts = [f'<!doctype html><html lang="{locale}"><meta charset="utf-8"><title>{title}</title><h1>{title}</h1><p>{note}</p>']
    for headers, rows in tables:
        parts.append('<table><thead><tr>'+''.join('<th>'+html.escape(s)+'</th>' for s in headers)+'</tr></thead><tbody>')
        parts.extend('<tr>'+''.join('<td>'+html.escape(str(value))+'</td>' for value in row)+'</tr>' for row in rows)
        parts.append('</tbody></table>')
    parts.append('<p>'+html.escape(snapshot)+'</p></html>')
    return ''.join(parts).encode()
