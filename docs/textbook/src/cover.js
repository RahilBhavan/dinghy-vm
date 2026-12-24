/* The cover: 512 squares for 512 MiB. The counts are measured (chapter 5), the positions are not. */
{const N=512,g=$('cv-grid'),order=[];let r=7;const rnd=n=>(r=(r*48271)%2147483647)%n;
 while(order.length<98){let a=rnd(N),n=2+rnd(7);while(n--&&order.length<98){if(a<N&&!order.includes(a))order.push(a);a++}}
 const back=order.filter((_,i)=>i%5===0),cells=[];
 for(let i=0;i<N;i++){const c=document.createElement('i');g.append(c);cells.push(c)}
 const say=[['98 MiB','in use while the VM is awake','Put it to sleep',order],['0 MiB','in use while it sleeps. Its memory is in a file','Wake it',[]],['About 20 MiB','in use after waking. It fetched only what it touched','Start again',back]];
 let k=0;const show=()=>{const[n,t,b,on]=say[k];$('cv-n').textContent=n;$('cv-t').textContent=t;$('cv-go').textContent=b;
  cells.forEach((c,i)=>{c.style.transitionDelay=(i%32)*14+'ms';c.className=on.includes(i)?'on':''})};
 $('cv-go').onclick=()=>{k=(k+1)%3;show()};show();addEventListener('beforeprint',()=>{k=0;show()})}
/* Mark the chapter being read in the contents. */
{const links=[...document.querySelectorAll('nav a')],marks=links.map(a=>document.querySelector(a.getAttribute('href')));
 const mark=()=>{let at=-1;marks.forEach((m,i)=>{if(m.getBoundingClientRect().top<innerHeight*.35)at=i});links.forEach((a,i)=>i===at?a.setAttribute('aria-current','true'):a.removeAttribute('aria-current'))};
 addEventListener('scroll',mark,{passive:true});mark();
 const d=document.querySelector('.mnav');d.onclick=e=>{if(e.target.closest('a'))d.open=false}}
