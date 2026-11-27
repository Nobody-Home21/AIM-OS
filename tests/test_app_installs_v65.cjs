const assert=require('node:assert/strict'),fs=require('node:fs'),{JSDOM}=require('jsdom');
const html=fs.readFileSync(process.argv[2],'utf8').match(/CONTROL_HTML = r'''([\s\S]*?)'''/)[1];
const dom=new JSDOM(html,{url:'http://localhost',runScripts:'outside-only'}),w=dom.window;
w.setInterval=()=>0;w.setTimeout=()=>0;w.confirm=()=>true;
w.eval(html.match(/<script>([\s\S]*?)<\/script>/)[1].replace(/boot\(\);?\s*$/,'')+'\napi=async(path,options)=>window.mockApi(path,options);toast=()=>{};');
let requests=[],rows=[{id:'open-webui',name:'Open WebUI',installed:true,running:true,install_method:'docker',installed_methods:['docker']}];
w.mockApi=async(path,options)=>{requests.push({path,options});if(path.includes('/interfaces-agents')&&!options)return {items:rows};return {items:[],id:'job'}};
(async()=>{
 await w.renderApps();
 let card=w.document.querySelector('#page-apps .detailcard');
 for(const verb of ['restart','stop','uninstall']){
  const button=[...card.querySelectorAll('button')].find(b=>b.getAttribute('onclick')?.includes("'"+verb+"'"));
  assert(button,'Missing '+verb+' control');await w.eval(button.getAttribute('onclick'));
  const req=requests.find(r=>r.path.endsWith('/'+verb));assert(req);assert.equal(JSON.parse(req.options.body).method,'docker');
 }
 rows=[{id:'librechat',name:'LibreChat',installed:false,recommended_method:'docker'}];await w.renderApps();
 card=w.document.querySelector('#page-apps .detailcard');await w.eval(card.querySelector('button').getAttribute('onclick'));
 assert.equal(JSON.parse(requests.find(r=>r.path.endsWith('/librechat/install')).options.body).method,'docker');
 console.log('10 app installation UI checks passed: installed method, restart, Stop, Remove, LibreChat Docker install');dom.window.close();
})().catch(e=>{console.error(e);dom.window.close();process.exit(1)});
