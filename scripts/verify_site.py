"""Browser acceptance for the authenticated storefront.

Preserves purchase, lost-response replay, source attribution, gallery, pause,
offline, loading, validation, responsive and print checks for its current routes.
"""
import hashlib
import json
import secrets
import time
from urllib.parse import urlsplit
from lab import BASE, fetch, get


def verify_browser(lab,check,products,admin_headers,capture=False):
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        browser=p.chromium.launch(channel='msedge',headless=True)
        context=browser.new_context(viewport={'width':1440,'height':1000})
        page=context.new_page();errors=[];console_errors=[];bad_assets=[];fault_active=[False]
        def observe(target):
            target.on('pageerror',lambda error:errors.append(str(error)))
            target.on('console',lambda message:console_errors.append(message.text) if message.type=='error' and not fault_active[0] else None)
            target.on('response',lambda response:bad_assets.append({'url':response.url,'status':response.status}) if response.status>=400 and response.request.resource_type in ('script','stylesheet','image','font') else None)
        observe(page)
        shots=lab.out/'screens'
        if capture: shots.mkdir()
        email='browser-'+secrets.token_hex(6)+'@example.test';password=secrets.token_urlsafe(24)
        page.goto(BASE+'/admin/shop/products/1');page.wait_for_url('**/admin/shop/login?*')
        check(page.locator('#auth-form').count()==1,'current storefront protects product UI with login')
        page.goto(BASE+'/admin/shop/register')
        for name,value in [('name','Browser buyer'),('email',email),('password',password)]:
            page.locator('[name="'+name+'"]').fill(value)
        page.locator('#auth-form button[type="submit"]').click();page.wait_for_url(BASE+'/admin/shop')
        page.locator('.shop-item').first.wait_for()
        check(page.locator('.shop-item').count()==12,'real browser registration reaches all twelve models')
        page.goto(BASE+'/admin/shop/does-not-exist')
        page.get_by_role('heading',name='Không tìm thấy trang').wait_for()
        check(page.get_by_role('link',name='Về danh sách sản phẩm').count()==1,'unknown route offers a working path back to catalog')
        def login(target,email,password,next_path):
            target.goto(BASE+'/admin/shop/login?next='+next_path)
            target.locator('[name="email"]').fill(email);target.locator('[name="password"]').fill(password)
            target.locator('#auth-form button[type="submit"]').click()
            target.wait_for_url(BASE+('/admin' if next_path=='admin' else next_path))
            target.wait_for_load_state('networkidle')

        photo=next(f for f in products[0]['files'] if f['kind']=='IMAGE')
        edit=BASE+'/api/store/admin/files/'+photo['id']
        check(fetch(edit,{'display_name':'QA renamed photograph','position':3},admin_headers,'PATCH')[0]==200,
              'admin can rename and reorder a photograph')
        try:
            live=get(BASE+'/api/store/products/1');first=next(f for f in live['files'] if f['kind']=='IMAGE')
            credit=next(i for i in live['source_metadata']['images'] if i['sha256']==first['sha256'])
            page.goto(BASE+'/admin/shop/products/1');page.wait_for_load_state('networkidle')
            page.locator('#photo').evaluate('(image)=>image.decode()')
            check(page.locator('#photo').get_attribute('src')==first['url']
                  and page.locator('#caption').inner_text().startswith(credit['caption'])
                  and page.locator('#caption a').get_attribute('href')==credit['license_url'],
                  'photo and attribution follow image hash after rename/reorder')
            if capture: page.locator('.shop-info').screenshot(path=str(shots/'gallery-reordered.png'))
        finally:
            check(fetch(edit,{'display_name':photo['display_name'],'position':photo['position']},admin_headers,'PATCH')[0]==200,
                  'restore private gallery order')
        for product in products:
            for width in (390,1440):
                page.set_viewport_size({'width':width,'height':1000})
                page.goto(BASE+'/admin/shop/products/'+str(product['id']));page.wait_for_load_state('networkidle')
                check(page.locator('h1').inner_text()==product['name'],'rendered model '+str(product['id'])+' '+str(width))
                page.locator('#photo').evaluate('(image)=>image.decode()')
                check(page.locator('#photo').evaluate('(image)=>image.naturalWidth>0'),'primary photo decodes '+str(product['id'])+' '+str(width))
                for button in page.locator('[data-photo]').all():
                    button.click();page.locator('#photo').evaluate('(image)=>image.decode()')
                    check(page.locator('#photo').evaluate('(image)=>image.naturalWidth>0'),'gallery decodes '+str(product['id'])+' '+str(width))
                    if capture and width==1440:page.locator('.shop-info').screenshot(path=str(shots/f"phone-{product['id']}-photo-{button.get_attribute('data-photo')}.png"))
                for source in product['source_metadata']['sources']:
                    check(page.locator('details a[href="'+source['url']+'"]').count()>0,
                          'manufacturer source retained on product '+str(product['id'])+' '+str(width))
                if capture: page.screenshot(path=str(shots/f"phone-{product['id']}-{width}.png"),full_page=True)
        page.set_viewport_size({'width':1440,'height':1000})
        page.goto(BASE+'/admin/shop/products/1');page.wait_for_load_state('networkidle')
        for name,value in [('recipient','Browser buyer'),('phone','0900000000'),('address','Browser private test address')]:
            page.locator('[name="'+name+'"]').fill(value)
        if capture: page.screenshot(path=str(shots/'checkout.png'),full_page=True)
        page.locator('#order-submit').click();page.wait_for_url('**/admin/shop/orders/*');page.wait_for_load_state('networkidle')
        order_id=urlsplit(page.url).path.rsplit('/',1)[1]
        check(len(order_id)==36,'browser checkout committed order and navigated to confirmation')
        check(lab.sql("SELECT count(*) total FROM st_orders WHERE id='"+order_id+"'")[0]['total']==1,'browser confirmation exists exactly once in PostgreSQL')
        if capture: page.screenshot(path=str(shots/'confirmation.png'),full_page=True)
        count=lab.sql('SELECT count(*) total FROM st_orders')[0]['total']
        page.goto(BASE+'/admin/shop/products/1');page.wait_for_load_state('networkidle')
        check(lab.sql('SELECT count(*) total FROM st_orders')[0]['total']==count,'reopening a confirmed product never auto-submits another order')

        lost=browser.new_context();lost_page=lost.new_page();observe(lost_page);login(lost_page,email,password,'/admin/shop/products/1')
        for name,value in [('recipient','Unknown result buyer'),('phone','0900000000'),('address','Private lost response test address')]:
            lost_page.locator('[name="'+name+'"]').fill(value)
        before_unknown=lab.sql('SELECT count(*) total FROM st_orders')[0]['total']
        def drop_response(route):
            response=route.fetch();check(response.status==201,'unknown-result fixture actually committed');route.abort('failed')
        fault_active[0]=True
        lost_page.route('**/api/store/orders',drop_response)
        lost_page.locator('#order-submit').click();lost_page.locator('#retry-order').wait_for()
        check(lost_page.locator('#order-submit').is_disabled(),'UNKNOWN_RESULT prevents a second submit')
        if capture: lost_page.screenshot(path=str(shots/'unknown-result.png'),full_page=True)
        lost_page.unroute('**/api/store/orders',drop_response);lost_page.locator('#retry-order').click()
        lost_page.wait_for_url('**/admin/shop/orders/*')
        check(lab.sql('SELECT count(*) total FROM st_orders')[0]['total']==before_unknown+1,'lost response replay creates no duplicate order')
        lost_page.wait_for_load_state('networkidle');lost.close();fault_active[0]=False

        context.clear_cookies();login(page,lab.env['STORE_ADMIN_EMAIL'],lab.env['STORE_ADMIN_PASSWORD'],'admin')
        page.goto(BASE+'/admin/shop?q=zzzz-no-such-phone');page.wait_for_load_state('networkidle')
        check(page.locator('.shop-item').count()==0 and 'Không tìm thấy sản phẩm' in page.locator('#status').inner_text()
              and 'zzzz-no-such-phone' in page.locator('#status').inner_text(),'empty search is explicit')
        if capture: page.screenshot(path=str(shots/'empty-search.png'),full_page=True)
        page.goto(BASE+'/admin/shop/products/1');page.wait_for_load_state('networkidle')
        fault_active[0]=True
        context.set_offline(True);page.locator('.shop-nav a[href="/admin/shop/orders"]').click();page.locator('#retry-page').wait_for()
        if capture: page.screenshot(path=str(shots/'offline.png'),full_page=True)
        context.set_offline(False);page.locator('#retry-page').click();page.wait_for_load_state('networkidle')
        page.locator('h1').filter(has_text='Đơn của tôi').wait_for()
        check(page.locator('#retry-page').count()==0,'offline state recovers through its real retry control')
        fault_active[0]=False
        pending=[]
        def hold_catalog(route):pending.append(route)
        page.route('**/api/store/products?*',hold_catalog);page.goto(BASE+'/admin/shop',wait_until='domcontentloaded')
        deadline=time.monotonic()+5
        while not pending and time.monotonic()<deadline:page.wait_for_timeout(50)
        check(bool(pending) and 'Đang tải' in page.locator('#status').inner_text(),'loading state holds a real catalog request')
        if capture: page.screenshot(path=str(shots/'loading.png'),full_page=True)
        for route in pending:route.continue_()
        page.unroute('**/api/store/products?*',hold_catalog);page.locator('.shop-item').first.wait_for()
        check(page.locator('.shop-item').count()==12,'loading resolves to live catalog')
        page.goto(BASE+'/admin/shop/products/1');page.wait_for_load_state('networkidle')
        page.locator('[name="phone"]').fill('abc');page.locator('#order-submit').click()
        check(page.locator('[name="phone"]').get_attribute('aria-invalid')=='true','phone validation rejects malformed input before submission')
        if capture: page.screenshot(path=str(shots/'validation.png'),full_page=True)
        paused={'sales_enabled':False,'downloads_enabled':False,'uploads_enabled':False,'reason':'Browser private pause',
                'version':get(BASE+'/api/store/availability')['version']}
        check(fetch(BASE+'/api/store/admin/operations',paused,admin_headers,'PUT')[0]==200,'browser fixture pauses new orders')
        page.reload();page.wait_for_load_state('networkidle')
        check(page.locator('#order-submit').is_disabled(),'purchase button visibly disabled during sales pause')
        if capture: page.screenshot(path=str(shots/'sales-paused.png'),full_page=True)
        resumed={**paused,'sales_enabled':True,'downloads_enabled':True,'uploads_enabled':True,
                 'version':get(BASE+'/api/store/availability')['version']}
        check(fetch(BASE+'/api/store/admin/operations',resumed,admin_headers,'PUT')[0]==200,'browser fixture resumes service')
        routes=[('home','/admin/shop'),('catalog','/admin/shop/products'),('detail','/admin/shop/products/1'),('orders','/admin/shop/orders'),
                ('categories','/admin/categories'),('admin','/admin'),('admin-products','/admin/products'),
                ('admin-orders','/admin/orders'),('media','/admin/documents?product=1'),
                ('operations','/admin/operations'),('dashboard','/__proxy/dashboard'),('workload','/workload')]
        layout=[]
        for width in (320,390,768,1024,1440):
            page.set_viewport_size({'width':width,'height':1000})
            for name,path in routes:
                page.goto(BASE+path);page.wait_for_load_state('networkidle')
                page.evaluate("async()=>{document.querySelectorAll('img[loading]').forEach(i=>i.loading='eager');await Promise.all([...document.images].map(i=>i.decode().catch(()=>{})));}")
                if capture: page.screenshot(path=str(shots/f'{name}-{width}.png'),full_page=True)
                overflow=page.evaluate('document.documentElement.scrollWidth>innerWidth+1')
                layout.append({'route':path,'width':width,'overflow':overflow})
                check(not overflow,'page overflow '+name+' '+str(width))
                if width==1440 and name in ('home','media','dashboard'):
                    page.emulate_media(media='print')
                    check(not page.locator('.skip').is_visible() if page.locator('.skip').count() else True,'print hides skip '+name)
                    if capture: page.pdf(path=str(shots/(name+'.pdf')),format='A4',print_background=True)
                    page.emulate_media(media='screen')
        check(not errors,'no browser JavaScript errors')
        check(not console_errors,'no unexpected browser console errors')
        check(not bad_assets,'no missing or failed browser assets')
        (lab.out/'layout.json').write_text(json.dumps(layout,indent=2),encoding='utf-8')
        browser.close()
