const {chromium}=require('playwright');
const assert=require('node:assert/strict'),fs=require('node:fs'),http=require('node:http');
const m='525002060',now=new Date().toISOString();
const status={ais_status:'AVAILABLE',vessels:[{mmsi:m,shipname:'KMP BAHARI NUSANTARA DENGAN NAMA PANJANG',latitude:1.4145,longitude:102.1435,sog:7.8,ais_update_at:now,live_ais_quality:'FRESH'}],vehicles:{bengkalis:{queue_car:123,queue_motor:86,last_received:now},pakning:{queue_car:44,queue_motor:21,last_received:now}},event_engine:{operational_vessels:{[m]:{port:'BENGKALIS',quality:'FRESH',berth:'BKL-01',sog:7.8,distances:{BENGKALIS:2.2,PAKNING:3.4}}},arrival_board:[],departure_board:[]}};
for(const port of ['BENGKALIS','PAKNING']){
 const other=port==='BENGKALIS'?'PAKNING':'BENGKALIS';
 const row={mmsi:m,board_port:port,other_port:other,board_kind:'ESTIMATE',board_time:now,board_color:'incoming',board_status:'MENUJU TERMINAL',ais_quality:'FRESH'};
 status.event_engine.arrival_board.push(row);
 status.event_engine.departure_board.push({...row,board_status:'ESTIMASI KEBERANGKATAN',board_berth:port==='BENGKALIS'?'BKL-01':'PKN-01'});
}
const server=http.createServer((req,res)=>{
 if(req.url==='/api/status'){res.setHeader('Content-Type','application/json');res.end(JSON.stringify(status));return}
 if(req.url==='/map-assets/maplibre-gl.js'||req.url==='/map-assets/maplibre-gl.css'){
  res.setHeader('Content-Type',req.url.endsWith('.js')?'text/javascript':'text/css');res.end(fs.readFileSync('.'+req.url));return;
 }
 if(['/','/bengkalis','/pakning'].includes(req.url)){res.setHeader('Content-Type','text/html; charset=utf-8');res.end(fs.readFileSync('public.html'));return}
 res.statusCode=404;res.end();
});
async function visible(page,selector,expected){assert.equal(await page.locator(selector).first().isVisible(),expected,selector)}
async function noOverflow(page){
 const result=await page.evaluate(()=>{
  const w=document.documentElement.clientWidth;
  const els=[...document.querySelectorAll('nav>*,.mapcard,.boards,.boards tbody tr,.boards tbody td,#moreInfo,.kpis,.kpi,.berths,.berth,#terminalInset')].filter(x=>x.getClientRects().length);
  return els.filter(x=>{const r=x.getBoundingClientRect();return r.left < -1 || r.right>w+1}).map(x=>({tag:x.tagName,id:x.id,className:x.className,text:x.textContent.slice(0,80),left:x.getBoundingClientRect().left,right:x.getBoundingClientRect().right,viewport:w}));
 });
 assert.deepEqual(result,[],'visible layout extends beyond viewport at '+page.viewportSize().width+'px');
 assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=document.documentElement.clientWidth+1));
}
(async()=>{
 await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
 const origin='http://127.0.0.1:'+server.address().port;
 const browser=await chromium.launch({headless:true,args:['--use-gl=angle','--use-angle=swiftshader','--enable-unsafe-swiftshader']});
 try{
  for(const width of [320,360,390,768,900,901,1024,1101,1280,1366,1920]){
   for(const port of ([390,1280].includes(width)?['bengkalis','pakning']:['bengkalis'])){
    const page=await browser.newPage({viewport:{width,height:width<=900?844:width<=1366?720:900}});
    const errors=[];page.on('pageerror',e=>errors.push(e.message));
    // Real vendored MapLibre with an offline vector-free style; no external maps/provider needed.
    await page.route('https://basemaps.cartocdn.com/**',r=>r.fulfill({status:200,contentType:'application/json',headers:{'Access-Control-Allow-Origin':'*'},body:JSON.stringify({version:8,sources:{},layers:[{id:'background',type:'background',paint:{'background-color':'#c7dee2'}}]})}));
    await page.goto(origin+'/'+port);
    await page.locator('#arrivals td.time').waitFor();
    await page.locator('#map .maplibregl-canvas').waitFor();
    await page.locator('#map .vessel-marker').first().waitFor();
    const mobile=width<=900;
    await visible(page,'#moreInfo',mobile);await visible(page,'#kpis',!mobile);
    await visible(page,'#terminalInset',!mobile);
    await visible(page,'#arrivals td.extra-cell',!mobile);
    await visible(page,'#departures td.extra-cell',!mobile);
    await visible(page,'#arrivals td.time',true);await visible(page,'#departures td.time',true);
    assert.ok((await page.locator('#title').textContent()).toLowerCase().includes(port));
    await noOverflow(page);
    if(mobile){
     assert.equal(await page.locator('#insetMap .maplibregl-canvas').count(),0,'inset must be lazy');
     const map=await page.locator('.mapcard').boundingBox(),schedule=await page.locator('.boards').boundingBox();
     assert.ok(map.y<schedule.y,'map must precede schedules');
     await page.locator('#mobileNav summary').click();await visible(page,'#mobileNav a',true);await page.locator('#mobileNav summary').click();
     await page.locator('#moreInfo').click();await visible(page,'#kpis',true);await visible(page,'#berths',true);await visible(page,'#arrivals td.extra-cell',true);await noOverflow(page);
     await page.locator('#moreInfo').click();await visible(page,'#kpis',false);
     await page.locator('#insetToggle').click();await visible(page,'#terminalInset',true);await page.locator('#insetMap .maplibregl-canvas').waitFor();await noOverflow(page);
     await page.locator('#insetToggle').click();await visible(page,'#terminalInset',false);
     await visible(page,'#map .vessel-label',false);
     await page.locator('#map .vessel-marker').first().click();await page.locator('#map .maplibregl-popup').waitFor();
     assert.match(await page.locator('#map .maplibregl-popup-content').textContent(),/BAHARI NUSANTARA/);
    }else{
     assert.equal(await page.locator('.layout').evaluate(e=>getComputedStyle(e).display),'grid');
     const k=await page.locator('#kpis').boundingBox(),map=await page.locator('.mapcard').boundingBox();
     assert.ok(k.x<map.x,'desktop columns preserved');
     const boardsFit=await page.locator('.boards .scroll').evaluateAll(panels=>panels.every(p=>p.scrollWidth<=p.clientWidth+1));
     assert.ok(boardsFit,'desktop schedule must not scroll horizontally at '+width+'px');
     const cellsFit=await page.locator('.boards td').evaluateAll(cells=>cells.every(c=>c.scrollWidth<=c.clientWidth+1));
     assert.ok(cellsFit,'desktop text must remain within its cells at '+width+'px');
    }
    assert.deepEqual(errors,[]);
    console.log('Responsive public dashboard passed:',port,width+'px');
    await page.close();
   }
  }
 }finally{await browser.close();server.close()}
})().catch(e=>{console.error(e);server.close();process.exitCode=1});
