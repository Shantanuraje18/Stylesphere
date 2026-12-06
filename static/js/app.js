(function(){
  const csrf=()=>document.querySelector('meta[name=csrf-token]').content;
  window.SS={csrf};
  const toast=document.getElementById('toast');let tt;
  window.SS.toast=function(msg){toast.textContent=msg;toast.classList.add('show');clearTimeout(tt);tt=setTimeout(()=>toast.classList.remove('show'),2600)};
  const tg=document.querySelector('.nav-toggle'),nav=document.getElementById('nav');
  if(tg)tg.addEventListener('click',()=>{const o=nav.classList.toggle('open');tg.setAttribute('aria-expanded',o)});
  // AJAX add-to-cart (falls back to normal form post without JS)
  document.addEventListener('submit',async e=>{
    const f=e.target.closest('form.js-add');if(!f)return;e.preventDefault();
    try{
      const r=await fetch(f.action,{method:'POST',body:new FormData(f),headers:{'X-Requested-With':'fetch','X-CSRF-Token':csrf()}});
      const j=await r.json();
      if(j.ok){document.getElementById('cartCount').textContent=j.count;SS.toast(j.message)}else SS.toast(j.message||'Could not add to cart');
    }catch(_){f.submit()}
  });
  // before/after comparison sliders
  document.querySelectorAll('[data-cmp]').forEach(c=>{
    const r=c.querySelector('.cmp-range'),b=c.querySelector('.cmp-before'),h=c.querySelector('.cmp-handle');
    const upd=()=>{const v=+r.value;b.style.clipPath='inset(0 '+(100-v)+'% 0 0)';h.style.left=v+'%'};
    r.addEventListener('input',upd);upd();
  });
})();
