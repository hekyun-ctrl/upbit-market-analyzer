import {inflateSync} from "node:zlib";
const history=new Map<number,any>();
const hosts=["uuws.rerrkvifj.com","uuws.lbank.com"];
function capture(host:string,end:number,lead:number,p=60){
 return new Promise<any>(resolve=>{
 const ws=new WebSocket("wss://"+host+"/ws/v3",{headers:{Origin:"https://www.lbank.com"}});
 ws.binaryType="arraybuffer";
 let latest:any=null,serial=0,done=false;
 const finish=()=>{if(done)return;done=true;clearInterval(timer);resolve(latest);try{ws.close()}catch{}};
 const timer=setInterval(()=>{
 const now=Date.now();
 if(now>end+5000)return finish();
 if(now<end-lead||ws.readyState!==1||serial>=24)return;
 try{ws.send(JSON.stringify({x:2,y:String(2000000001+serial++),z:1,a:{i:"BTCUSDT_"+p/60+"m"},e:JSON.stringify({bvc:"202",isUsd:1})}))}catch{finish()}
 },220);
 ws.onerror=ws.onclose=finish;
 ws.onmessage=ev=>{try{
 const received=Date.now();
 const b=Buffer.from(ev.data);
 const f=JSON.parse((b[0]===123?b:inflateSync(b,{maxOutputLength:1048576})).toString());
 if(f.x!==2||f.z!==3||!Number.isInteger(+f.y)||+f.y<2000000001||+f.y>=2000000001+serial||f.d?.length!==1)return;
 const r=f.d[0];
 if(r.a!=="BTCUSDT"||r.b!==p/60+"m")return;
 if(r.c===end/1000)return finish();
 if(r.c===end/1000-p&&r.k>=end/1000&&r.k<=f.w/1000&&f.w>=end&&f.w<=received&&received<=end+5000&&(!latest||f.w>=latest.server_ms))
 latest={raw:r,server_ms:f.w,received_ms:received,host};
 }catch{}};
 });
}
async function loop(){
 while(true){
 const end=(Math.floor(Date.now()/60000)+1)*60000;
 await Bun.sleep(Math.max(0,end-Date.now()-18000));
 try{
 const five=end%300000===0?Promise.all(hosts.map((h,i)=>capture(h,end,i?700:550,300))):null;
 const rows=await Promise.all(hosts.map((h,i)=>capture(h,end,i?700:550)));
 if(rows.every(Boolean))history.set(end/1000-60,rows);
 if(five){const refs=await five;if(refs.every(Boolean))history.set(-(end/1000-300),refs);console.log("FIVE",end/1000,refs.map(Boolean))}
 for(const k of history.keys())if(Math.abs(k)<end/1000-86400)history.delete(k);
 console.log("BACKUP",end/1000,rows.map(Boolean),history.size);
 }catch{console.warn("capture failed")}
 await Bun.sleep(Math.max(0,end+5100-Date.now()));
 }
}
Bun.serve({hostname:"::",port:8080,fetch(req){
 const url=new URL(req.url);
 if(url.pathname!=="/minutes"||req.method!=="GET")return new Response(null,{status:404});
 return Response.json(url.searchParams.getAll("s").slice(0,60).map(s=>history.get(+s)).filter(Boolean));
}});
loop();