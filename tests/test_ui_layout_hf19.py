"""Real-browser layout checks. Set AIM_TEST_BROWSER to an installed Chromium.

The fixture intercepts all requests and supplies no production credentials.
No browser is downloaded by this suite.
"""
from __future__ import annotations
import os
from pathlib import Path
import re
import pytest

playwright = pytest.importorskip('playwright.sync_api')
BROWSER = os.environ.get('AIM_TEST_BROWSER', '')
pytestmark = pytest.mark.skipif(not BROWSER or not Path(BROWSER).is_file(), reason='Set AIM_TEST_BROWSER to an installed Chromium for viewport QA')
SOURCE = Path(__file__).resolve().parents[1] / 'core/aim-os-v05/py/control_plane_v05.py'

@pytest.fixture(scope='module')
def browser():
    with playwright.sync_playwright() as pw:
        engine = pw.chromium.launch(executable_path=BROWSER, headless=True,
            args=['--no-sandbox', '--no-zygote', '--disable-dev-shm-usage'])
        yield engine
        engine.close()

@pytest.fixture
def page(browser):
    html = re.search(r"CONTROL_HTML = r'''([\s\S]*?)'''", SOURCE.read_text()).group(1)
    html = re.sub(r'boot\(\);\s*(?=</script>)', '', html)
    tab = browser.new_page()
    tab.route('**/*', lambda route: route.fulfill(body=html if route.request.url.endswith('/control') else '{}', content_type='text/html' if route.request.url.endswith('/control') else 'application/json'))
    tab.goto('https://aim.test/control')
    tab.evaluate("""() => {
      document.getElementById('login').classList.add('hidden');
      key='offline-layout-test';
      renderCurrent=async()=>{document.getElementById('page-'+current).innerHTML='<p style="min-height:1400px">Offline layout fixture</p>'};
      startTokenPolling=()=>{};
      showPage('overview');
    }""")
    yield tab
    tab.close()

@pytest.mark.parametrize('width,height', [(1440,900),(1366,768),(1280,720),(1024,600),(940,320),(900,500),(683,384),(390,844),(320,568),(640,360)])
def test_every_navigation_entry_reachable(page, width, height):
    page.set_viewport_size({'width':width,'height':height})
    compact = width <= 900
    buttons = page.locator('#nav .navbtn')
    assert buttons.count() == 14
    for index in range(buttons.count()):
        if compact:
            page.locator('#navToggle').click()
            assert page.locator('#navToggle').get_attribute('aria-expanded') == 'true'
        button = buttons.nth(index)
        button.scroll_into_view_if_needed()
        box=button.bounding_box()
        assert box is not None
        assert box['x'] >= -1 and box['x']+box['width'] <= width+1
        assert box['y'] >= -1 and box['y']+box['height'] <= height+1
        assert box['height'] >= 40
        button.click()
        assert button.get_attribute('aria-current') == 'page'
        if compact:
            assert page.locator('#navToggle').get_attribute('aria-expanded') == 'false'
            assert not page.locator('#nav').is_visible()
    if not compact:
        page.evaluate('window.scrollTo(0, 400)')
        assert abs(page.locator('.sidebar').bounding_box()['y']) <= 1
        before=page.evaluate('window.scrollY')
        page.locator('#nav [data-page="overview"]').scroll_into_view_if_needed()
        assert page.evaluate('window.scrollY') == before
        assert page.locator('.sidebar').evaluate('(el)=>getComputedStyle(el).overflowY') == 'auto'
        page.locator('.sidebottom').scroll_into_view_if_needed()
        footer=page.locator('.sidebottom').bounding_box()
        assert footer['y']+footer['height'] <= height+1
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth+1')


def test_compact_menu_keyboard_and_focus(page):
    page.set_viewport_size({'width':390,'height':600})
    page.locator('#navToggle').click()
    page.locator('#nav [data-page="settings"]').focus()
    page.keyboard.press('Escape')
    assert page.locator('#navToggle').get_attribute('aria-expanded') == 'false'
    assert page.locator('#navToggle').evaluate('(el)=>document.activeElement===el')
    page.keyboard.press('Enter')
    assert page.locator('#navToggle').get_attribute('aria-expanded') == 'true'
    page.locator('#nav [data-page="settings"]').focus()
    page.keyboard.press('Enter')
    assert page.locator('#nav [data-page="settings"]').get_attribute('aria-current') == 'page'
    assert page.locator('#navToggle').evaluate('(el)=>document.activeElement===el')

@pytest.mark.parametrize('width,height', [(1366,768),(390,844),(320,568)])
def test_enrollment_identity_and_controls_do_not_clip(page, width, height):
    page.set_viewport_size({'width':width,'height':height})
    page.evaluate("""async () => {
      snapshot={workers:[],cluster:{mode:'cluster',pending_workers:[]},coordinator:{storage:{}}};
      api=async path=>path==='/aim/v66/enrollment/requests'?{items:[{request_id:'request-layout',node_id:'3c8bb676-243c-44ae-beef-783a13c51133',name:'AIM Worker 03',address:'192.0.2.23',fingerprint:'a'.repeat(64),state:'pending',expires_at:Date.now()/1000+900}]}:{items:[]};
      document.querySelectorAll('.contentpage').forEach(el=>el.classList.remove('active'));
      document.getElementById('page-cluster').classList.add('active');
      renderCluster();await refreshEnrollmentRequests();
    }""")
    card=page.locator('.enrollment-card')
    assert card.bounding_box()['height'] < 700
    assert card.evaluate('(el)=>el.scrollWidth<=el.clientWidth+1')
    for label in card.locator('.kv>div').all():
        assert label.bounding_box()['width'] > 100
    button=card.locator('.primarybtn');button.scroll_into_view_if_needed()
    assert button.is_visible() and button.is_enabled()
    box=button.bounding_box();assert box['x']>=0 and box['x']+box['width']<=width+1
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth+1')
