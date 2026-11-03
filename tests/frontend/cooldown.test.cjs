const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

async function setup() {
  const banner = {hidden: true, textContent: ''};
  const sites = [];
  const state = {brushSitesReceivedAt: 100000};
  let now=100000;
  const dependencies = {
    './dom.js': {$: () => banner},
    './brush-sites.js': {brushSites: () => sites},
    './state.js': {state},
  };
  const context=vm.createContext({Date: {now: () => now}});
  const entry=new vm.SourceTextModule(fs.readFileSync(path.join(__dirname,'../../webapp/static/modules/cooldown.js'),'utf8'),{context});
  await entry.link(name => new vm.SyntheticModule(Object.keys(dependencies[name]),function() {
    for(const [k,v] of Object.entries(dependencies[name]))this.setExport(k,v);
  },{context}));
  await entry.evaluate();
  return {app:entry.namespace,banner,sites,advance(seconds){now+=seconds*1000;}};
}

test('prominent banner counts down every second and disappears only at deadline',async()=>{
 const env=await setup();env.sites.push({site_name:'M-Team',enabled:true,cooldown_remaining_seconds:65,cooldown_source:'upstream'});
 env.app.renderCooldownBanner();assert.equal(env.banner.hidden,false);assert.match(env.banner.textContent,/M-Team.*1 分 5 秒.*服务端.*冷却结束后才重试/);
 env.advance(1);env.app.renderCooldownBanner();assert.match(env.banner.textContent,/1 分 4 秒/);
 env.advance(63);env.app.renderCooldownBanner();assert.equal(env.banner.hidden,false);assert.match(env.banner.textContent,/0 分 1 秒/);
 env.advance(1);env.app.renderCooldownBanner();assert.equal(env.banner.hidden,true);
});
test('fallback is identified and stopped sites do not promise automatic retries',async()=>{
 const env=await setup();env.sites.push({site_name:'M-Team',enabled:false,cooldown_remaining_seconds:3601,cooldown_source:'fallback'});
 env.app.renderCooldownBanner();assert.match(env.banner.textContent,/1 小时 0 分 1 秒/);assert.match(env.banner.textContent,/未提供有效时间/);assert.match(env.banner.textContent,/刷流已停用/);assert.doesNotMatch(env.banner.textContent,/结束后才重试/);
});
test('cooldown text handles string values and never displays negative time',async()=>{
 const env=await setup();assert.equal(env.app.cooldownRemaining({cooldown_remaining_seconds:'20'},5),15);assert.equal(env.app.cooldownRemaining({cooldown_remaining_seconds:2},10),0);assert.equal(env.app.cooldownRemaining({},1),0);
});
