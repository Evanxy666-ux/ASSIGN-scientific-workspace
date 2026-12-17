"""Follow a passed CPU journey in headed Chrome on an isolated loopback instance."""
import csv
import hashlib
import json
import argparse
import tempfile
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from zipfile import ZipFile


def audit(port, parent, journey_file):
    from playwright.sync_api import sync_playwright, expect

    root = Path(__file__).resolve().parents[1]
    parent.mkdir(parents=True, exist_ok=True)
    base = f'http://127.0.0.1:{port}'
    journey = json.loads(journey_file.read_text(encoding='utf-8'))
    if journey.get('status') != 'PASS':
        raise ValueError('Supply a passed browser journey receipt from this instance.')
    rid = next(s['evidence'] for s in journey['steps'] if s['step']=='study created')
    version = next(s['evidence'] for s in journey['steps'] if s['step']=='selected screening version')
    out = Path(tempfile.mkdtemp(prefix='unified-navigation-', dir=parent))
    print(out, flush=True)
    receipt = dict(origin=base, study=rid, source_journey=journey_file.name, external_requests=[], errors=[], downloads={}, routes=[], status='INCOMPLETE')

    def digest(data):
        return hashlib.sha256(data).hexdigest()

    def save():
        (out/'receipt.json').write_text(json.dumps(receipt, ensure_ascii=False, indent=2), encoding='utf-8')

    def collect(page, control, name):
        with page.expect_download(timeout=35000) as d:
            control.click()
        file = out / name
        d.value.save_as(file)
        receipt['downloads'][name] = digest(file.read_bytes())
        return file

    def post(page, button, suffix):
        with page.expect_response(lambda r:r.request.method=='POST' and urlsplit(r.url).path.endswith(suffix),timeout=45000) as r:
            page.get_by_role('button',name=button,exact=True).click()
        assert r.value.ok,(suffix,r.value.status)
        return r.value.json()

    def guard(route):
        u=urlsplit(route.request.url)
        if u.scheme in ('http','https') and u.netloc != urlsplit(base).netloc:
            receipt['external_requests'].append(u.netloc)
            route.abort()
        else:
            route.continue_()

    def nav(page, name, path):
        link=page.locator(f'#research-navigation a[href^="/{path}?"]').first
        if link.count():
            link.click()
        else:
            page.goto(f'{base}/{path}?study={rid}')
        if path in ('candidates','literature','binding-predictions','syncraft','reports','target-fishing'):
            expect(page.locator('.study-pipeline li')).to_have_count(6)
            expect(page.locator('.study-pipeline [aria-current="step"]')).to_have_count(1)
        if path!='reports':
            expect(page.get_by_test_id('manuscript-controls')).to_have_count(0)
        page.wait_for_load_state('networkidle')
        url = urlsplit(page.url)
        assert url.path.rstrip('/')=='/'+path and parse_qs(url.query).get('study')==[rid], (name,url.path)
        expect(page.get_by_role('heading',level=1)).to_be_visible()
        receipt['routes'].append({'path':url.path,'title':page.get_by_role('heading',level=1).inner_text()})
        save()

    def verify_coordinates(p):
        p.get_by_text('Structure contacts and comparison',exact=True).click()
        observations=[]
        for step in journey['steps']:
            if not step['step'].startswith('PLIP '):
                continue
            name=step['step'].split(' ',1)[1]
            if name not in ('complex.pdb','complex.cif'):
                continue
            aid=step['evidence']['analysis']
            expected=next(s['evidence'] for s in journey['steps'] if s['step']=='verified 3D coordinates '+name)
            card=p.get_by_role('link',name='Download original PLIP XML',exact=True).and_(p.locator(f'a[href*="{aid}"]')).locator('..')
            with p.expect_response(lambda r:urlsplit(r.url).path.endswith('/'+aid+'/structure')) as fetched:
                card.get_by_role('button',name='View verified 3D coordinates').click()
            assert fetched.value.ok and digest(fetched.value.body()) == expected
            canvas=card.get_by_test_id('verified-coordinate-preview')
            before=canvas.screenshot(path=out/(name+'-initial.png'))
            slider=card.get_by_role('slider').first
            slider.focus()
            slider.press('End')
            p.wait_for_function("(c)=>c.dataset.yaw==='180'",arg=canvas.element_handle())
            after=canvas.screenshot(path=out/(name+'-rotated.png'))
            assert before!=after
            observations.append(dict(input=name,analysis=aid,coordinates_sha256=expected,initial_sha256=digest(before),rotated_sha256=digest(after)))
        if journey.get('plip')=='PASS':
            assert len(observations)==2
        receipt['renderings']=observations

    def run(browser):
        ctx=browser.new_context(viewport={'width':1366,'height':920},accept_downloads=True,service_workers='block')
        ctx.route('**/*',guard)
        p=ctx.new_page()
        p.set_default_timeout(16000)
        p.on('pageerror', lambda e:receipt['errors'].append(str(e)[:160]))
        try:
            response = ctx.request.get(base+'/api/v1/health/local-review', max_redirects=0)
            assert response.ok and response.json().get('mode') == 'local-review' and response.json().get('status') == 'READY'
            p.goto(base,wait_until='networkidle')
            p.get_by_role('button',name='English',exact=True).click()
            p.get_by_role('button').filter(has=p.get_by_text(journey['study'],exact=True)).click()
            expect(p.get_by_role('heading',name=journey['study'],exact=True)).to_be_visible()
            for path in ('candidates','literature','binding-predictions','interactions','admet','syncraft','evidence','target-fishing'):
                name=path
                nav(p,name,path)
                if path == 'candidates':
                    intake=p.get_by_test_id('molecular-intake')
                    if intake.get_attribute('open') is None:intake.locator('summary').first.click()
                    scope=p.locator('.scope-panel')
                    if scope.get_attribute('open') is None:scope.locator('summary').click()
                    p.get_by_label('Screening version').select_option(version)
                    expect(p.get_by_test_id('candidate-comparison')).to_have_attribute('data-version',version)
                if path == 'interactions':
                    verify_coordinates(p)
            res=post(p,'Generate and download 3D query (.sdf)','/handoffs')
            sdf=collect(p,p.get_by_role('button',name='Download query SDF'),'query.sdf')
            manifest=collect(p,p.get_by_role('button',name='Download handoff manifest'),'handoff-manifest.json')
            mf=json.loads(manifest.read_text(encoding='utf-8'))
            assert digest(sdf.read_bytes())==mf['sdf_sha256'] and mf['research_id']==rid
            source=root/'examples/target_fishing_demo.csv'
            sourcehash=digest(source.read_bytes())
            binding=out/'synthetic-attribution.csv'
            with binding.open('w',encoding='utf-8',newline='') as f:
                w=csv.writer(f)
                w.writerow(['query_sdf_sha256','query_inchikey','result_sha256'])
                w.writerow([mf['sdf_sha256'],mf['full_inchikey'],sourcehash])
            p.get_by_label('Returned original CSV').set_input_files(source)
            p.get_by_text('Advanced · attribution').click()
            p.get_by_label('Query attribution receipt (optional CSV)').set_input_files(binding)
            p.get_by_label('Return source').select_option('SIMULATED')
            rr=post(p,'Register returned result','/returns')
            assert rr['source_sha256']==sourcehash and rr['receipt_sha256']==digest(binding.read_bytes())
            assert rr['binding_status']=='MATCHED_USER_SUPPLIED' and rr['row_count']==2 and rr['provenance']=='SIMULATED'
            assert rr['scientific_status']=='TARGET_HYPOTHESES_ONLY' and rr['provider_attestation']=='NOT_VERIFIED'
            expect(p.get_by_text('DEMO-MODEL-A-POCKET-1',exact=True).first).to_be_visible()
            returned=collect(p,p.get_by_role('button',name='Download original return CSV').first,'returned.csv')
            assert returned.read_bytes()==source.read_bytes()
            receipt['fishing']={'handoff':mf.get('handoff_id'),'return':rr['id'],'source_sha256':sourcehash,'sdf_sha256':mf['sdf_sha256'],'binding':rr['binding_status'],'provenance':rr['provenance'],'observed_rows':rr['row_count']}
            p.screenshot(path=out/'target-fishing.png',full_page=True)
            nav(p,'Research reports','reports')
            for lang in ('en','zh'):
                p.get_by_test_id('manuscript-controls').locator('select[name=locale]').select_option(lang)
                report=post(p,'Generate report','/manuscript-reports')
                snapshot=report['snapshot_sha256']
                row=p.get_by_test_id('manuscript-library').locator('[data-report-id="'+report['id']+'"]')
                file=collect(p,row.get_by_role('button',name='ZIP',exact=True),lang+'-fishing.zip')
                assert digest(file.read_bytes())==report['exports']['zip']
                with ZipFile(file) as z:
                    m=json.loads(z.read('manifest.json'))
                    assert m['snapshot_sha256']==snapshot and all(digest(z.read(k))==v for k,v in m['files'].items())
                    assert 'evidence/'+sourcehash in m['files'] and 'evidence/'+mf['sdf_sha256'] in m['files']
                    data=z.read('snapshot.json').decode('utf-8')
                    assert all(v in data for v in ('SIMULATED','MATCHED_USER_SUPPLIED','DEMO-MODEL-A-POCKET-1','DEMO-MODEL-B-POCKET-2'))
                p.screenshot(path=out/f'report-{lang}.png',full_page=False)
            receipt['snapshot']=snapshot
            p.get_by_role('button',name='English',exact=True).click()
            p.set_viewport_size({'width':390,'height':844})
            p.reload(wait_until='networkidle')
            menu=p.get_by_role('button',name='Open navigation')
            menu.click()
            expect(menu).to_have_attribute('aria-expanded','true')
            p.screenshot(path=out/'mobile-navigation.png')
            p.keyboard.press('Escape')
            expect(menu).to_be_focused()
            menu.click()
            nav(p,'Target fishing','target-fishing')
            expect(p.get_by_text('DEMO-MODEL-A-POCKET-1',exact=True).first).to_be_visible()
            assert p.evaluate('document.documentElement.scrollWidth <= innerWidth + 1'), 'mobile document overflows'
            p.reload(wait_until='networkidle')
            expect(p.get_by_text('DEMO-MODEL-B-POCKET-2',exact=True).first).to_be_visible()
            p.screenshot(path=out/'mobile-fishing.png')
            receipt['mobile']={'width':390,'height':844,'escape_focus_restored':True,'study_persisted':True,'return_persisted':True,'horizontal_overflow':False}
            assert not receipt['errors'] and not receipt['external_requests']
            receipt['status']='PASS'
        except Exception as e:
            receipt['failure']=str(e)[:600]
            p.screenshot(path=out/'failure.png')
            raise
        finally:
            save()
            ctx.close()

    with sync_playwright() as pw:
        with pw.chromium.launch(channel='chrome',headless=False) as browser:
            receipt['chrome']=browser.version
            run(browser)
    print('PASS',out/'receipt.json')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--test-port', required=True, type=int)
    parser.add_argument('--output-parent', required=True, type=Path)
    parser.add_argument('--journey-receipt', required=True, type=Path, help='Passing test_cpu_journey.py receipt for this same running instance')
    args = parser.parse_args()
    if not 20770 <= args.test_port <= 65535:
        parser.error('Use a disposable loopback port >=20770.')
    audit(args.test_port, args.output_parent, args.journey_receipt)
