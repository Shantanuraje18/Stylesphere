/* Stylesphere virtual try-on studio. Designed & Built by Shantanuraje Chandrakant Nimbalkar */
(function(){
  const $=id=>document.getElementById(id), root=$('tryon');
  const S={product:+root.dataset.product||null,token:null,last:null,studio:false,
           st:{x:.5,y:.4,w:.5,rot:0,size:1,op:1,aspect:1,baseRot:0}};
  const el={stage:$('stage'),cmp:$('cmp'),after:$('afterImg'),before:$('beforeImg'),studio:$('studio'),sp:$('studioPerson'),
    sg:$('studioGarment'),loading:$('loading'),lt:$('loadingText'),tier:$('tierBadge'),tog:$('studioToggle'),notes:$('notices'),
    ctl:$('studioControls'),size:$('sSize'),rot:$('sRot'),op:$('sOp'),dl:$('downloadBtn')};
  const toast=m=>SS.toast(m);

  function busy(on,txt){el.loading.hidden=!on;if(txt)el.lt.textContent=txt}

  async function process(file){
    if(!S.product){toast('No outfits available yet.');return}
    const fd=new FormData();fd.append('product_id',S.product);
    if(file)fd.append('photo',file,file.name||'photo.jpg');else if(S.token)fd.append('person_token',S.token);
    busy(true,file?'Reading your photo and fitting the outfit...':'Fitting outfit...');
    try{
      const r=await fetch(root.dataset.process,{method:'POST',body:fd,headers:{'X-CSRF-Token':SS.csrf()}});
      let j;try{j=await r.json()}catch(_){throw new Error('bad response')}
      if(!j.ok)throw new Error(j.message||'failed');
      render(j);
    }catch(e){toast('Could not reach the try-on service. Check your connection and try again.')}
    finally{busy(false)}
  }

  function render(j){
    S.last=j;S.token=j.person_token==='demo'?null:j.person_token;
    el.stage.classList.add('has');
    el.after.src=j.result_url;el.before.src=j.person_url;
    el.sp.src=j.person_url;el.sg.src=j.garment_url;
    el.tier.hidden=false;el.tier.dataset.tier=j.tier;
    el.tier.textContent=(j.is_demo?'Demo model - ':'')+j.tier_label;
    el.notes.innerHTML='';(j.notices||[]).forEach(n=>{const li=document.createElement('li');li.textContent=n;el.notes.appendChild(li)});
    el.tog.hidden=false;setDownload(j.download_url);
    const p=j.placement||{};
    Object.assign(S.st,{x:p.cx??.5,y:p.cy??.4,w:p.w??.5,baseRot:p.rot||0,aspect:p.aspect||1,size:1,rot:0,op:1});
    el.size.value=100;el.rot.value=0;el.op.value=100;
    applyStudio();
    setStudio(j.tier===3);            // Tier 3: hand control to the user immediately
    el.cmp.querySelector('.cmp-range').dispatchEvent(new Event('input'));
  }

  function setDownload(url){el.dl.href=url||'#';el.dl.setAttribute('aria-disabled',url?'false':'true');if(url)el.dl.setAttribute('download','')}

  function setStudio(on){
    S.studio=on;el.studio.hidden=!on;el.ctl.hidden=!on;
    el.cmp.style.display=on?'none':'';
    el.tog.textContent=on?'Back to before / after':'Fine-tune by hand';el.tog.setAttribute('aria-pressed',on);
    if(!on&&S.last)el.stage.classList.add('has');
  }

  function applyStudio(){
    const s=S.st,g=el.sg;
    g.style.left=(s.x*100)+'%';g.style.top=(s.y*100)+'%';
    g.style.width=(s.w*s.size*100)+'%';g.style.height='auto';
    g.style.opacity=s.op;
    g.style.transform='translate(-50%,-50%) rotate('+(s.baseRot+s.rot)+'deg)';
  }

  // ---- drag with pointer events (mouse, touch, pen)
  let drag=null;
  el.sg.addEventListener('pointerdown',e=>{
    e.preventDefault();el.sg.setPointerCapture(e.pointerId);
    drag={x:e.clientX,y:e.clientY,ox:S.st.x,oy:S.st.y};
  });
  el.sg.addEventListener('pointermove',e=>{
    if(!drag)return;const r=el.studio.getBoundingClientRect();
    S.st.x=drag.ox+(e.clientX-drag.x)/r.width;S.st.y=drag.oy+(e.clientY-drag.y)/r.height;applyStudio();
  });
  ['pointerup','pointercancel'].forEach(t=>el.sg.addEventListener(t,()=>{drag=null}));
  el.size.addEventListener('input',()=>{S.st.size=el.size.value/100;applyStudio()});
  el.rot.addEventListener('input',()=>{S.st.rot=+el.rot.value;applyStudio()});
  el.op.addEventListener('input',()=>{S.st.op=el.op.value/100;applyStudio()});
  el.sg.addEventListener('wheel',e=>{e.preventDefault();S.st.size=Math.min(2.2,Math.max(.4,S.st.size*(e.deltaY<0?1.05:.95)));el.size.value=Math.round(S.st.size*100);applyStudio()},{passive:false});
  el.tog.addEventListener('click',()=>setStudio(!S.studio));
  $('sReset').addEventListener('click',()=>{if(S.last)render(S.last);setStudio(true)});

  // ---- save the hand-adjusted look (renders the canvas at the photo's real resolution)
  $('sSave').addEventListener('click',async()=>{
    if(!S.last)return;
    try{
      const load=src=>new Promise((ok,no)=>{const i=new Image();i.onload=()=>ok(i);i.onerror=no;i.src=src});
      const [p,g]=await Promise.all([load(S.last.person_url),load(S.last.garment_url)]);
      const c=document.createElement('canvas');c.width=p.naturalWidth;c.height=p.naturalHeight;
      const x=c.getContext('2d');x.drawImage(p,0,0);
      const w=S.st.w*S.st.size*c.width,h=w*(g.naturalHeight/g.naturalWidth);
      x.save();x.translate(S.st.x*c.width,S.st.y*c.height);x.rotate((S.st.baseRot+S.st.rot)*Math.PI/180);
      x.globalAlpha=S.st.op;x.shadowColor='rgba(0,0,0,.3)';x.shadowBlur=c.width/80;x.shadowOffsetY=c.width/200;
      x.drawImage(g,-w/2,-h/2,w,h);x.restore();
      const blob=await new Promise(r=>c.toBlob(r,'image/jpeg',.93));
      const fd=new FormData();fd.append('image',blob,'look.jpg');
      const r=await fetch(root.dataset.save,{method:'POST',body:fd,headers:{'X-CSRF-Token':SS.csrf()}});
      const j=await r.json();if(!j.ok)throw 0;
      el.after.src=j.result_url;setDownload(j.download_url);S.last.result_url=j.result_url;
      toast('Look saved - use Download final look.');
    }catch(_){toast('Could not save that look. Try again.')}
  });

  // ---- photo sources
  const pick=f=>{if(f)process(f)};
  $('photoInput').addEventListener('change',e=>{pick(e.target.files[0]);e.target.value=''});
  $('captureInput').addEventListener('change',e=>{pick(e.target.files[0]);e.target.value=''});
  $('demoBtn').addEventListener('click',()=>{S.token=null;process(null)});
  ['dragenter','dragover'].forEach(t=>el.stage.addEventListener(t,e=>{e.preventDefault();el.stage.classList.add('drag')}));
  ['dragleave','drop'].forEach(t=>el.stage.addEventListener(t,e=>{e.preventDefault();el.stage.classList.remove('drag')}));
  el.stage.addEventListener('drop',e=>{const f=e.dataTransfer.files[0];if(f)pick(f)});

  // live camera (needs HTTPS or localhost; the "Take photo" button covers phones over plain HTTP)
  const cam=$('camDialog'),vid=$('camVideo');let stream;
  if(navigator.mediaDevices&&navigator.mediaDevices.getUserMedia&&window.isSecureContext){
    $('camBtn').hidden=false;
    $('camBtn').addEventListener('click',async()=>{
      try{stream=await navigator.mediaDevices.getUserMedia({video:{facingMode:'user',width:{ideal:1280},height:{ideal:1280}}});
        vid.srcObject=stream;cam.showModal()}catch(_){toast('Camera blocked - use "Take photo" or "Upload photo" instead.')}
    });
    const stop=()=>{if(stream)stream.getTracks().forEach(t=>t.stop());cam.open&&cam.close()};
    $('camClose').addEventListener('click',stop);cam.addEventListener('close',()=>{if(stream)stream.getTracks().forEach(t=>t.stop())});
    $('camSnap').addEventListener('click',()=>{
      const c=document.createElement('canvas');c.width=vid.videoWidth||960;c.height=vid.videoHeight||1280;
      const x=c.getContext('2d');x.translate(c.width,0);x.scale(-1,1);x.drawImage(vid,0,0);   // un-mirror the selfie
      c.toBlob(b=>{stop();pick(new File([b],'camera.jpg',{type:'image/jpeg'}))},'image/jpeg',.92);
    });
  }

  // ---- outfit switching (re-uses the same photo; pose is cached server-side so this is near-instant)
  function selectProduct(btn){
    document.querySelectorAll('.thumb').forEach(t=>t.classList.toggle('on',t===btn));
    S.product=+btn.dataset.id;$('pName').textContent=btn.dataset.name;$('pPrice').textContent=btn.dataset.price;$('buyId').value=S.product;
    $('addOutfit').disabled=false;history.replaceState(null,'','?product_id='+S.product);process(null);
  }
  $('thumbs').addEventListener('click',e=>{const b=e.target.closest('.thumb');if(b)selectProduct(b)});
  $('filterChips').addEventListener('click',e=>{
    const c=e.target.closest('.chip');if(!c)return;
    document.querySelectorAll('#filterChips .chip').forEach(x=>x.classList.toggle('on',x===c));
    document.querySelectorAll('.thumb').forEach(t=>t.hidden=!!c.dataset.cat&&t.dataset.cat!==c.dataset.cat);
  });

  // ---- add this outfit to cart
  $('addOutfit').addEventListener('click',async()=>{
    const fd=new FormData();fd.append('product_id',S.product);
    try{const r=await fetch('/cart/add',{method:'POST',body:fd,headers:{'X-Requested-With':'fetch','X-CSRF-Token':SS.csrf()}});
      const j=await r.json();if(j.ok){document.getElementById('cartCount').textContent=j.count;toast(j.message)}else toast(j.message||'Could not add to cart')}
    catch(_){toast('Could not add to cart. Check your connection.')}
  });
  el.dl.addEventListener('click',e=>{if(el.dl.getAttribute('aria-disabled')==='true')e.preventDefault()});

  // first paint: show the product on the demo model straight away
  if(S.product)process(null);
})();
