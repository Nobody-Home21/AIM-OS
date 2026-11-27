const assert=require('node:assert/strict'),fs=require('node:fs'),{JSDOM}=require('jsdom');
const html=fs.readFileSync(process.argv[2],'utf8').match(/CONTROL_HTML = r'''([\s\S]*?)'''/)[1];
const dom=new JSDOM(html,{url:'http://localhost',runScripts:'outside-only'}),w=dom.window;
w.setInterval=()=>0;w.setTimeout=()=>0;
w.eval(html.match(/<script>([\s\S]*?)<\/script>/)[1].replace(/boot\(\);?\s*$/,'')+'\nwindow.setRuntimeJobs=(items)=>{runtimeJobs={items}}');
function buttons(row){const el=w.document.createElement('div');el.innerHTML=w.runtimeActions(row);return el;}
(async()=>{
 let el=buttons({id:'ollama',installed:false,daemonless:true});assert.equal(el.querySelector('button').textContent,'Install');assert(!el.textContent.includes('Uninstall'));
 el=buttons({id:'ollama',installed:true,daemonless:true,local_execution_allowed:false});assert(el.textContent.includes('Uninstall'));assert(!el.textContent.includes('Restart'));assert(!el.textContent.includes('Start'));
 el=buttons({id:'llama_cpp',installed:true,optional:false,local_execution_allowed:false});assert(el.textContent.includes('Uninstall'));
 el=buttons({id:'llama_cpp',installed:false,install_blocked:true,conflicts:['docker']});assert(el.querySelector('button').disabled);assert(el.textContent.includes('Uninstall docker first'));
 el=buttons({id:'docker',installed:true,running:true,install_blocked:true,conflicts:['ollama']});assert(![...el.querySelectorAll('button')].find(b=>b.textContent==='Uninstall').disabled);assert(![...el.querySelectorAll('button')].find(b=>b.textContent==='Stop').disabled);
 el=buttons({id:'llama_cpp',install_blocked:true,conflicts:['<img src=x onerror=alert(1)>']});assert.equal(el.querySelector('img'),null);
 w.setRuntimeJobs([{kind:'runtime.install',state:'running',payload:{runtime:'docker'}}]);el=buttons({id:'ollama',installed:true});assert([...el.querySelectorAll('button')].every(b=>b.disabled));
 w.setRuntimeJobs([]);w.mockItems=['llama_cpp','ollama','docker'].map(id=>({id,name:id,installed:false,healthy:false,optional:true,local_execution_allowed:false}));
 w.eval('api=async function(path){return path.includes("runtimes")?{items:window.mockItems}:{items:[]}}');await w.renderRuntimes();
 assert(!w.document.getElementById('page-runtimes').textContent.includes('toolchain needs attention'));assert(w.document.getElementById('page-runtimes').textContent.includes('Only one of Ollama, llama.cpp, or Docker'));
 assert.deepEqual(Array.from(w.runtimeState({daemonless:true,installed:true,healthy:true})),['Management ready','good']);
 console.log('9 runtime UI checks passed: optional defaults, Ollama/llama uninstall controls, conflicts, cleanup access, escaping, global busy state, fresh-node view, management health');dom.window.close();
})().catch(e=>{console.error(e);dom.window.close();process.exit(1)});
