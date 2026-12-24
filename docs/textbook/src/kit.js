const NS='http://www.w3.org/2000/svg', $=id=>document.getElementById(id);
const H='var(--hot)',L='var(--soft)',F='var(--fill)',E='var(--edge)';
function el(p,n,a={},t){const e=document.createElementNS(NS,n);for(const k in a)e.setAttribute(k,a[k]);if(t!=null)e.textContent=t;p.append(e);return e}
/* Draw at the real width, and again whenever the width changes. */
function fit(id,h,label,draw){const box=$(id);const go=()=>{const w=box.clientWidth;if(!w)return;box.textContent='';
 const t=typeof h==='function'?h(w):h,s=el(box,'svg',{height:t,viewBox:`0 0 ${w} ${t}`,role:'img','aria-label':typeof label==='function'?label():label});draw(s,w)};
 new ResizeObserver(go).observe(box);go();return go}
function arrow(s,d,x,y,dir,c,o={}){el(s,'path',{d,fill:'none',stroke:c,'stroke-width':o.w||1.5,'stroke-dasharray':o.dash||'none'});
 const a={r:[-8,-4,-8,4],l:[8,-4,8,4],d:[-4,-8,4,-8],u:[-4,8,4,8]}[dir];
 el(s,'path',{d:`M${x+a[0]} ${y+a[1]}L${x} ${y}L${x+a[2]} ${y+a[3]}`,fill:'none',stroke:c,'stroke-width':o.w||1.5})}
function rect(s,x,y,w,h,o={}){return el(s,'rect',{x,y,width:w,height:h,rx:4,fill:o.stroke===H&&!(o.dash&&o.dash!=='none')?'var(--hotfill)':o.fill||'none',stroke:o.stroke||E,'stroke-width':o.w||1,'stroke-dasharray':o.dash||'none'})}
/* Columns of boxes joined by arrows. get() returns {alt, cols:[{t,u,items:[{t,s,u,hot,off}]}], links:[[col,row,col,row,hot]]}.
   s is a short label for phones, u a second line, off a dashed empty box. */
function columns(id,h,get){return fit(id,h,()=>get().alt,(s,w)=>{const st=get(),n=w<520,k=st.cols.length,cw=n?(w-(k-1)*30)/k:Math.min(k===2?260:176,(w-(k-1)*(k===2?60:w<720?62:90))/k),g=(w-k*cw)/(k-1),top=44,at=[];
 st.cols.forEach((c,i)=>{const x=i*(cw+g),gap=c.items.length>5?4:12,bh=(h-top-10-(c.items.length-1)*gap)/c.items.length;
  el(s,'text',{x,y:14,class:'h'},c.t);el(s,'text',{x,y:31,class:'s'},n&&c.us!=null?c.us:c.u);
  at[i]=c.items.map((b,j)=>{const y=top+4+j*(bh+gap);
   rect(s,x,y,cw,bh,{fill:b.off?'none':F,stroke:b.hot?H:E,w:b.hot?2.5:1,dash:b.off?'4 4':'none'});
   const two=b.u&&bh>38;el(s,'text',{x:x+9,y:y+bh/2+(two?-3:5),class:b.off&&!b.hot&&!b.u?'s':(b.hot||b.u?'h':'')},n&&b.s!=null?b.s:b.t);
   if(two)el(s,'text',{x:x+9,y:y+bh/2+15,class:'s'},n&&b.us!=null?b.us:b.u);return{x,y:y+bh/2}})});
 for(const pass of[0,1])(st.links||[]).forEach(([a,i,b,j,hot])=>{if(!!hot!==!!pass)return;const p=at[a][i],q=at[b][j],r=b>a,x1=r?p.x+cw:p.x,x2=r?q.x-2:q.x+cw+2,m=(x2-x1)*.5;
  arrow(s,`M${x1} ${p.y}C${x1+m} ${p.y} ${x2-m} ${q.y} ${x2+(r?-1:1)} ${q.y}`,x2,q.y,r?'r':'l',hot?H:L,{w:hot?2.5:1.2})})})}
/* A list of steps that is always fully visible. Choosing one redraws the figure under it. steps: [who, what, state] */
function stepper(id,steps,make){const box=$(id);box.innerHTML='<ol class="steps">'+steps.map((x,i)=>`<li><button data-i="${i}"><span>${i+1}</span><span class="who">${x[0]}</span><span>${x[1]}</span></button></li>`).join('')
 +`</ol><div class="ctl"><button class="btn" data-go="-1">Back</button><button class="btn" data-go="1">Next step</button><span></span></div><div id="${id}-fig"></div>`;
 let k=0;const [back,next]=box.querySelectorAll('.btn'),count=box.querySelector('.ctl span');
 const redraw=make(id+'-fig',()=>({...steps[k][2],alt:`Step ${k+1}: ${steps[k][0]} ${steps[k][1]}.`}));
 const go=i=>{k=Math.max(0,Math.min(steps.length-1,i));box.querySelectorAll('.steps button').forEach((b,j)=>j===k?b.setAttribute('aria-current','step'):b.removeAttribute('aria-current'));
  back.disabled=k===0;next.disabled=k===steps.length-1;count.textContent=`${k+1} of ${steps.length}`;redraw()};
 box.onclick=e=>{const b=e.target.closest('button');if(b)go(b.dataset.i!=null?+b.dataset.i:k+ +b.dataset.go)};box.go=go;box.size=steps.length;go(0);
 addEventListener('beforeprint',()=>go(steps.length-1))} /* on paper, show how it ends */
/* Labelled bars on one scale from zero. rows: [label, value, shown, highlighted] */
function bars(id,max,rows){$(id).className='bars';$(id).innerHTML=rows.map(([t,v,r,on])=>`<div class="bar${on?' on':''}"><div class="l"><span>${t}</span><span><b>${r}</b></span></div><div class="t"><i style="width:${100*v/max}%;min-width:${v?2:0}px"></i></div></div>`).join('')}
/* Every measurement as a dot on one axis. rows: [label, values, note] */
function strip(id,max,every,unit,rows){fit(id,30+rows.length*92,rows.map(r=>r[0]+': '+r[2]).join('. '),(s,w)=>{const x=v=>8+(w-16)*v/max;
 rows.forEach(([t,vs,note],i)=>{const y=i*92;el(s,'text',{x:0,y:y+14,class:'h'},t);el(s,'text',{x:w,y:y+14,'text-anchor':'end',class:'s'},note);
  const used={},col=v=>Math.round(x(v)/8);vs.forEach(v=>used[col(v)]=(used[col(v)]||0)+1);const lift=Math.min(5,50/Math.max(...Object.values(used))),seen={};
  [...vs].sort((a,b)=>a-b).forEach(v=>{const c=col(v),n=seen[c]=(seen[c]||0)+1;el(s,'circle',{cx:x(v),cy:y+78-(n-1)*lift,r:4,fill:i?L:'var(--hotbar)',stroke:i?'none':H,'stroke-width':1,'fill-opacity':.8})});
  el(s,'path',{d:`M8 ${y+83}H${w-8}`,stroke:E})});
 for(let v=0;v<=max;v+=every)el(s,'text',{x:x(v),y:rows.length*92+12,'text-anchor':v===0?'start':v===max?'end':'middle',class:'s'},v+(v===max?' '+unit:''))})}
/* A length of time cut into parts, to scale. parts: [label, amount, shown, highlighted] */
function cut(id,parts){$(id).innerHTML='<div class="cut">'+parts.map(p=>`<i class="${p[3]?'on':''}" style="flex:${p[1]} 0 0"></i>`).join('')+'</div><div class="key">'+parts.map(p=>`<span>${p[3]?'<b class="term">'+p[0]+'</b>':p[0]} <b>${p[2]}</b></span>`).join('')+'</div>'}
