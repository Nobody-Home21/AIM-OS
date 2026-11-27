"""Worker portal browser behavior and viewport tests against an isolated mock API."""
from __future__ import annotations
import ast
import copy
import json
import os
from pathlib import Path
from urllib.parse import urlsplit
import pytest

playwright=pytest.importorskip('playwright.sync_api')
BROWSER=os.environ.get('AIM_TEST_BROWSER','')
pytestmark=pytest.mark.skipif(not BROWSER or not Path(BROWSER).is_file(),reason='Set AIM_TEST_BROWSER to an installed Chromium for portal UI QA')
SOURCE=Path(__file__).resolve().parents[1]/'core/aim-os-v05/py/worker_portal_hf19.py'
FRESH={
    'hostname':'aim-worker-03','node_id':'3c8bb676-243c-44ae-beef-783a13c51133',
    'state':'fresh','coordinator':'','enrolled':False,'ever_enrolled':False,
    'automatic_enrollment_allowed':True,'activation_required':False,'agent_running':False,
    'pairing_code':'ABCDEFGHIJKLMNOPQRSTUVWXYZ',
    'discovery':{'status':'pending','candidates':[{'url':'http://192.0.2.1:7800','name':'AIM Orchestrator'}]},
}

class MockPortal:
    def __init__(self):
        tree=ast.parse(SOURCE.read_text());self.assets={}
        for node in tree.body:
            if isinstance(node,ast.Assign):
                for target in node.targets:
                    if getattr(target,'id','') in ('PAGE','CSS','JS'):
                        self.assets[target.id]=ast.literal_eval(node.value)
        self.status=copy.deepcopy(FRESH);self.requests=[];self.enroll_error=None
    def route(self,route):
        path=urlsplit(route.request.url).path
        if path in ('/','/portal.css','/portal.js'):
            name,mime={'/':('PAGE','text/html'),'/portal.css':('CSS','text/css'),'/portal.js':('JS','application/javascript')}[path]
            route.fulfill(body=self.assets[name],content_type=mime);return
        body=json.loads(route.request.post_data or '{}')
        self.requests.append({'path':path,'method':route.request.method,'body':body,'headers':route.request.headers})
        if path=='/api/status':
            route.fulfill(json=self.status);return
        if path=='/api/enroll':
            if self.enroll_error:
                route.fulfill(status=409,json={'error':self.enroll_error});return
            self.status.update(enrolled=True,ever_enrolled=True,automatic_enrollment_allowed=False,state='enrolled',coordinator='https://192.0.2.1:7845',pairing_code='')
            route.fulfill(json={'enrolled':True,'message':'Enrollment complete; membership approval is pending.'});return
        route.fulfill(json={'message':'Action completed.'})
    def mutations(self,path):
        return [r for r in self.requests if r['path']==path and r['method']=='POST']

@pytest.fixture(scope='module')
def browser():
    with playwright.sync_playwright() as pw:
        engine=pw.chromium.launch(executable_path=BROWSER,headless=True,args=['--no-sandbox','--no-zygote','--disable-dev-shm-usage'])
        yield engine;engine.close()

@pytest.fixture
def portal(browser):
    mock=MockPortal();page=browser.new_page(viewport={'width':1280,'height':800})
    page.route('**/*',mock.route);page.goto('https://worker.test:7846/')
    yield page,mock
    page.close()

def unlock(page):
    page.locator('#key').fill('portal-test-access-key')
    page.locator('#loginForm button').click()
    playwright.expect(page.locator('#workspace')).to_be_visible()
    playwright.expect(page.locator('#refresh')).to_be_enabled()

def choose_file(page,data):
    page.locator('#file').set_input_files({'name':'aim-enrollment.json','mimeType':'application/json','buffer':data})


def test_fresh_worker_unlock_and_discovery_selection(portal):
    page,mock=portal
    assert not page.locator('#workspace').is_visible() and not mock.requests
    unlock(page)
    assert page.locator('#key').input_value()==''
    assert page.locator('#pairing').input_value()==FRESH['pairing_code']
    assert page.locator('#resume').is_disabled()
    assert page.locator('#autoSection').is_visible()
    assert not page.locator('#replacement').is_visible()
    assert all(r['headers']['authorization']=='Bearer portal-test-access-key' for r in mock.requests)
    assert page.evaluate('localStorage.length===0&&sessionStorage.length===0')
    page.locator('#candidates button').click()
    playwright.expect(page.locator('#refresh')).to_be_enabled()
    assert mock.mutations('/api/discovery/select')[0]['body']=={'url':'http://192.0.2.1:7800'}

@pytest.mark.parametrize('state,enrolled,ever', [('offline',True,True),('partial',False,True),('orphaned',False,False)])
def test_prior_enrollment_requires_deliberate_replacement(portal,state,enrolled,ever):
    page,mock=portal;mock.status.update(state=state,enrolled=enrolled,ever_enrolled=ever,automatic_enrollment_allowed=False,coordinator='https://old-coordinator.invalid:7845',pairing_code='')
    unlock(page)
    assert not page.locator('#autoSection').is_visible()
    assert page.locator('#replacement').is_visible()
    assert page.locator('#upload').inner_text()=='Back up identity and re-enroll'
    assert 'REPLACE '+FRESH['node_id'] in page.locator('#confirmationLabel').inner_text()
    assert not mock.mutations('/api/enroll')


def test_file_upload_success_is_explicit_and_clears_selected_file(portal):
    page,mock=portal;unlock(page)
    bundle={'schema':'aim.enrollment.v59','token':'test-only-enrollment-token'}
    choose_file(page,json.dumps(bundle).encode());page.locator('#upload').click()
    playwright.expect(page.locator('#message')).to_contain_text('Enrollment complete')
    playwright.expect(page.locator('#refresh')).to_be_enabled()
    assert mock.mutations('/api/enroll')[0]['body']['bundle']==bundle
    assert page.locator('#file').input_value()==''
    assert not page.locator('#autoSection').is_visible()
    assert page.locator('#replacement').is_visible()


def test_invalid_and_oversized_uploads_never_reach_api(portal):
    page,mock=portal;unlock(page)
    choose_file(page,b'{not json');page.locator('#upload').click()
    playwright.expect(page.locator('#message')).to_contain_text('not valid JSON')
    playwright.expect(page.locator('#refresh')).to_be_enabled()
    assert not mock.mutations('/api/enroll')
    choose_file(page,b' '*65537);page.locator('#upload').click()
    playwright.expect(page.locator('#message')).to_contain_text('64 KiB')
    assert not mock.mutations('/api/enroll')


def test_upload_rejection_preserves_file_and_confirmation_for_correction(portal):
    page,mock=portal;mock.status.update(enrolled=True,ever_enrolled=True,automatic_enrollment_allowed=False);mock.enroll_error='Expired enrollment package'
    unlock(page);choose_file(page,b'{"schema":"aim.enrollment.v59"}')
    page.locator('#previousMembership').select_option('unreachable');page.locator('#confirmation').fill('REPLACE '+FRESH['node_id'])
    page.locator('#upload').click();playwright.expect(page.locator('#message')).to_contain_text('Expired enrollment package')
    assert page.locator('#file').input_value().endswith('aim-enrollment.json')
    assert page.locator('#confirmation').input_value()=='REPLACE '+FRESH['node_id']
    assert mock.mutations('/api/enroll')[0]['body']['previous_membership']=='unreachable'


def test_metadata_is_text_and_refresh_preserves_upload_drafts(portal):
    page,mock=portal;mock.status.update(hostname='<img src=x onerror=alert(1)>',enrolled=True,ever_enrolled=True,automatic_enrollment_allowed=False)
    unlock(page)
    assert page.locator('#nodeTitle').inner_text()==mock.status['hostname'] and page.locator('img').count()==0
    choose_file(page,b'{}');page.locator('#confirmation').fill('REPLACE draft');page.locator('#previousMembership').select_option('unreachable')
    page.locator('#refresh').click();playwright.expect(page.locator('#refresh')).to_be_enabled()
    assert page.locator('#file').input_value().endswith('aim-enrollment.json')
    assert page.locator('#confirmation').input_value()=='REPLACE draft'
    assert page.locator('#previousMembership').input_value()=='unreachable'


def test_lock_clears_upload_material_and_ignores_late_status(portal):
    page,mock=portal;unlock(page);choose_file(page,b'{"token":"test-only-token"}')
    page.evaluate("document.getElementById('confirmation').value='REPLACE draft'")
    page.evaluate("""() => {window.portalNativeFetch=window.fetch;window.fetch=(url,options)=>url==='/api/status'?new Promise(resolve=>{window.releasePortalStatus=()=>resolve(new Response(JSON.stringify({hostname:'late worker',node_id:'late-node',state:'fresh',automatic_enrollment_allowed:true,pairing_code:'LATESECRET'}),{status:200,headers:{'Content-Type':'application/json'}}))}):window.portalNativeFetch(url,options);void refresh().catch(()=>{});} """)
    page.locator('#logout').click();page.evaluate('window.releasePortalStatus()');page.wait_for_timeout(60)
    assert not page.locator('#workspace').is_visible()
    assert page.locator('#login').is_visible()
    assert page.locator('#pairing').input_value()==''
    assert page.locator('#file').input_value()==''
    assert page.locator('#confirmation').input_value()==''
    assert page.evaluate('token===""')

@pytest.mark.parametrize('width,height', [(1440,900),(390,844),(320,568),(940,320),(683,384)])
def test_portal_layout_reaches_all_controls_without_horizontal_clipping(portal,width,height):
    page,mock=portal;page.set_viewport_size({'width':width,'height':height});unlock(page)
    assert page.evaluate('document.documentElement.scrollWidth<=innerWidth+1')
    for selector in ('#logout','#scan','#reset','#upload'):
        control=page.locator(selector);control.scroll_into_view_if_needed();box=control.bounding_box()
        assert box['x']>=-1 and box['x']+box['width']<=width+1
        assert box['height']>=43 and box['y']+box['height']<=height+1
    screenshots=os.environ.get('AIM_UI_SCREENSHOT_DIR')
    if screenshots:
        destination=Path(screenshots);destination.mkdir(parents=True,exist_ok=True)
        page.locator('#autoSection').screenshot(path=str(destination/f'portal-auto-{width}x{height}.png'))


def test_long_hostname_does_not_overflow_small_screen(portal):
    page,mock=portal;page.set_viewport_size({'width':320,'height':568});mock.status['hostname']='worker-'+('x'*180)
    unlock(page)
    assert page.evaluate('document.documentElement.scrollWidth<=innerWidth+1')


def test_lock_remains_available_during_an_action_and_late_action_cannot_unlock(portal):
    page,mock=portal;unlock(page)
    page.evaluate("""() => {window.portalNativeFetch=window.fetch;window.fetch=(url,options)=>url==='/api/discovery/check'?new Promise(resolve=>{window.releasePortalAction=()=>resolve(new Response(JSON.stringify({message:'Late action'}),{status:200,headers:{'Content-Type':'application/json'}}))}):window.portalNativeFetch(url,options)}""")
    page.locator('#scan').click();page.wait_for_function('typeof window.releasePortalAction==="function"')
    assert page.locator('#logout').is_enabled()
    page.locator('#logout').click();page.evaluate('window.releasePortalAction()');page.wait_for_timeout(60)
    assert page.locator('#login').is_visible() and not page.locator('#workspace').is_visible()
    assert page.locator('#pairing').input_value()==''
    assert page.locator('#loginForm button').is_enabled()
    assert page.locator('#message').inner_text()=='Portal locked.'
