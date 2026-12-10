const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const source = fs.readFileSync(path.join(__dirname,"../../XunleiBridge/miniapp/worker.js"),"utf8")
    .split('document.getElementById("pair").addEventListener')[0];
async function test() {
    const hash="b".repeat(40);
    const folder="D:\\temporary\\film";
    const tasks=new Map([["21",{id:"21",protocol:"bt",status:"running",meta:{res:{files:[{name:"film.mp4"},{name:"unused.mp4",download:false}]},opts:{path:folder},req:{url:"magnet:?xt=urn:btih:"+hash}}}],["22",{}]]);
    let calls=0;
    const api={list:async()=>({ids:[...tasks.keys()],total:tasks.size}),detail:async({id})=>tasks.get(id),
        delete:async({id,deleteFiles})=>{assert.equal(id,"21");assert.equal(deleteFiles,false);calls++;tasks.delete(id);return {id,deleted:true};}};
    const ctx={URL,setTimeout,clearTimeout,xunlei:{tasks:api},document:{getElementById:()=>({})}};
    vm.createContext(ctx);vm.runInContext(source,ctx);
    const cmd={id:"21",folder,hash,nonce:"test",shared:false};
    assert.notEqual((await ctx.removeFilmTask({...cmd,hash:"wrong"})).outcome,"absent");
    assert.notEqual((await ctx.removeFilmTask({...cmd,shared:true})).outcome,"absent");
    assert.equal(calls,0);
    assert.equal((await ctx.removeFilmTask(cmd)).outcome,"absent");
    assert.equal((await ctx.removeFilmTask(cmd)).outcome,"absent");
    assert.equal(calls,1);assert.deepEqual([...tasks.keys()],["22"]);
    const files=[{name:"film.mp4",size:100,download:true},{name:"other.mp4",size:200,download:true}];
    tasks.set("21",{id:"21",protocol:"bt",meta:{res:{files},opts:{path:folder},req:{url:"magnet:?xt=urn:btih:"+hash}}});
    assert.notEqual((await ctx.removeFilmTask({...cmd,shared:true,preserveOtherFiles:true,members:[{name:"film.mp4",size:100}]})).outcome,"absent");
    assert.equal((await ctx.removeFilmTask({...cmd,shared:true,preserveOtherFiles:true,members:files})).outcome,"absent");
    assert.equal((await ctx.removeFilmTask({...cmd,shared:true,preserveOtherFiles:true,members:files})).outcome,"absent");
    assert.equal(calls,2);
    assert.deepEqual([...tasks.keys()],["22"]);
    console.log("Thunder removal contract passed including shared members and retained files");
}
test().catch(e=>{console.error(e);process.exitCode=1;});
