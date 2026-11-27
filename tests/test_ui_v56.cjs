const assert = require('node:assert/strict');
const fs = require('node:fs');
const { JSDOM } = require('jsdom');
const source=fs.readFileSync(process.argv[2],'utf8');
const html=source.match(/CONTROL_HTML = r'''([\s\S]*?)'''/)[1];
const dom=new JSDOM(html,{url:'http://localhost',runScripts:'outside-only'});
const w=dom.window;
w.setInterval=()=>0;w.setTimeout=()=>0;
w.confirm=()=>true;
const script=html.match(/<script>([\s\S]*?)<\/script>/)[1].replace(/boot\(\);?\s*$/,'');
w.eval(script+'\nwindow.markExtensionsDirty=()=>{extensionDirty=true}; window.markCacheDirty=()=>{cacheDirty=true};');
const requests=[];
let revision=1;
const registry=()=>({revision,servers:{'safe':{enabled:true},'<img src=x onerror=alert(1)>':{enabled:true}},skills:{},gateway_url:'http://127.0.0.1:18090/mcp'});
let cache={enabled:false,path:'/var/cache/aim-os/coordinator-kv',max_bytes:8589934592,ttl_seconds:86400,entries:0,bytes:0,free_bytes:1e10,stats:{},storage_ready:true};
w.eval('api = async function(url, options){ return window.mockAPI(url,options) }; toast = function(){}');
w.mockAPI=async(url,options)=>{
 requests.push({url,options});
 if(options?.method==='PUT'){
  const body=JSON.parse(options.body);
  if(url.includes('/extensions/')){assert.equal(body.expected_revision,1);revision++;return {};}
  cache={...cache,...body};return cache;
 }
 if(url==='/aim/v57/agents/runs')return [{id:'run-1',state:'succeeded',model:'local',steps:2,response:'<img src=x onerror=alert(1)>'},{id:'b'.repeat(32),state:'running',model:'local',steps:1}];
 if(url==='/aim/v58/agents/storage-jobs')return [{id:'backup-job',kind:'agent-storage.restore',state:'succeeded',result:{previous_state:'/var/lib/aim-os/state.pre-restore-verified',text:'<img src=x onerror=alert(1)>'}}];
 if(url==='/aim/v57/agents/capabilities')return {profile:'trusted-full-access'};
 if(url==='/aim/v56/extensions')return registry();
 if(url==='/aim/v56/cache')return cache;
 if(url==='/aim/v56/cache/drives')return {blockdevices:[{name:'sda',size:'1T',mountpoints:['/mnt/data'],children:[]}]};
 return {id:'job-1'};
};
(async()=>{
 await w.renderExtensions();
 assert.equal(w.document.querySelector('#extensionsList img'),null);
 w.document.getElementById('extensionId').value='draft';
 w.document.getElementById('extensionSpec').value='{"transport":"http","url":"http://localhost:19000/mcp","enabled":true}';
 w.markExtensionsDirty();revision=9;await w.renderExtensions();
 assert.equal(w.document.getElementById('extensionId').value,'draft');
 await w.saveExtension();assert.equal(requests.filter(r=>r.options?.method==='PUT').length,1);
 await w.renderCache();w.document.getElementById('kvPath').value='/mnt/data/custom';w.markCacheDirty();await w.renderCache();
 assert.equal(w.document.getElementById('kvPath').value,'/mnt/data/custom');
 await w.loadCacheDrives();w.document.getElementById('kvDrive').value='/mnt/data';w.selectCacheDrive();
 assert.equal(w.document.getElementById('kvPath').value,'/mnt/data/aim-kv-cache');
 w.document.getElementById('kvEnabled').checked=true;await w.saveCache();assert.equal(cache.enabled,true);
 w.document.getElementById('secretName').value='SERVICE_TOKEN';w.document.getElementById('secretValue').value='test-secret';
 await w.extensionAction('set-secret');assert.equal(w.document.getElementById('secretValue').value,'');
 await w.renderAgents();assert.equal(w.document.querySelector('#agentRuns img'),null);
 w.document.getElementById('agentModel').value='test-model';w.document.getElementById('agentPrompt').value='Verify UID';
 await w.renderAgents();assert.equal(w.document.getElementById('agentPrompt').value,'Verify UID');
 await w.runAgentTask();const task=JSON.parse(requests.find(r=>r.url.endsWith('/agent-run')).options.body);assert.equal(task.model,'test-model');assert.equal(task.prompt,'Verify UID');
 await w.checkAgentCapabilities();assert.ok(w.document.getElementById('agentCapabilities').textContent.includes('trusted-full-access'));
 assert.equal(w.document.querySelector('#agentStorageJobs img'),null);assert.ok(w.document.getElementById('agentStorageJobs').textContent.includes('state.pre-restore-verified'));
 assert.ok(Array.from(w.document.querySelectorAll('#agentRuns button')).some(b=>b.textContent==='Cancel task'));
 await w.cancelAgentRun('b'.repeat(32));assert.ok(requests.some(r=>r.url==='/aim/v58/agents/runs/'+'b'.repeat(32)+'/cancel'&&r.options.method==='POST'));
 w.document.getElementById('agentArchive').value='/var/backups/aim-os/reviewed.zip';await w.renderAgents();assert.equal(w.document.getElementById('agentArchive').value,'/var/backups/aim-os/reviewed.zip');
 for(const action of ['backup','verify-backup','restore']){await w.agentStorage(action);const r=requests.find(r=>r.url==='/aim/v58/agents/storage/'+action);const b=JSON.parse(r.options.body);assert.equal(b[action==='backup'?'destination':'source'],'/var/backups/aim-os/reviewed.zip')}
 const ids=Array.from(w.document.querySelectorAll('[id]')).map(e=>e.id);assert.equal(new Set(ids).size,ids.length);
 process.stdout.write('17 UI checks passed: escaped backup/restore receipts, cancellation, backup, verification, restore, archive draft preservation, agent output escaping, task draft preservation, task submission, capability display, escaping, draft/revision, save, drive selection, cache settings, secret clearing, unique IDs\n');
 dom.window.close();
})().catch(e=>{process.stderr.write(e.stack+'\n');process.exitCode=1;dom.window.close()});
