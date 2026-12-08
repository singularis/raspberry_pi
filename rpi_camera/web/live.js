var rec=false,mode='',poll=null,img=document.getElementById('v'),banner=document.getElementById('banner');
var actx=null,playHead=0,soundOn=false;
function mmss(s){s=s|0;var m=(s/60)|0;s=s%60;return (m<10?'0':'')+m+':'+(s<10?'0':'')+s;}
function liveOn(){banner.className='';img.src='/video_feed?t='+Date.now();}
function liveOff(){img.removeAttribute('src');banner.className='show';}
function armSound(){
  var AC=window.AudioContext||window.webkitAudioContext;
  if(!AC)return;
  if(!actx){
    try{actx=new AC({sampleRate:16000});}
    catch(e){actx=new AC();}
  }
  if(actx.state==='suspended')actx.resume();
  if(soundOn)return;
  soundOn=true;
  fetch('/audio').then(function(r){
    if(!r.ok||!r.body){soundOn=false;return;}
    var reader=r.body.getReader(),left=new Uint8Array(0),header=true;
    function pump(){
      reader.read().then(function(res){
        if(res.done){soundOn=false;return;}
        var chunk=res.value;
        if(left.length){
          var both=new Uint8Array(left.length+chunk.length);
          both.set(left); both.set(chunk,left.length);
          chunk=both; left=new Uint8Array(0);
        }
        var off=0;
        if(header){
          if(chunk.length<44){left=chunk; pump(); return;}
          off=44; header=false;
        }
        var n=chunk.length-off, even=n-(n%2);
        if(n%2)left=chunk.slice(off+even);
        if(even>0){
          var pcm=new Int16Array(chunk.slice(off,off+even).buffer);
          var f32=new Float32Array(pcm.length);
          for(var i=0;i<pcm.length;i++)f32[i]=pcm[i]/32768;
          var buf=actx.createBuffer(1,f32.length,16000);
          buf.getChannelData(0).set(f32);
          var src=actx.createBufferSource();
          src.buffer=buf; src.connect(actx.destination);
          var now=actx.currentTime;
          if(playHead<now+0.05)playHead=now+0.08;
          src.start(playHead);
          playHead+=buf.duration;
        }
        pump();
      }).catch(function(){soundOn=false;});
    }
    pump();
  }).catch(function(){soundOn=false;});
}
function show(j){
  rec=!!(j&&j.recording);
  mode=(j&&j.mode)||'';
  var aud=document.getElementById('aud'),b=document.getElementById('rec');
  aud.className=mode==='audio'?'on':'';
  b.className=mode==='av'?'on':'';
  aud.textContent=mode==='audio'?'■ '+mmss(j.elapsed_s):'Audio';
  b.textContent=mode==='av'?'■ '+mmss(j.elapsed_s):'Records';
  document.getElementById('note').textContent=(j&&j.error)||(rec?(j.file||''):'');
  if(mode==='av')liveOff();
  else if(!img.getAttribute('src'))liveOn();
  if(rec&&!poll)poll=setInterval(function(){fetch('/record').then(r=>r.json()).then(show);},1000);
  if(!rec&&poll){clearInterval(poll);poll=null;}
}
function go(kind){
  var stop=mode===kind;
  if(!stop&&kind==='av')liveOff();
  fetch('/record?on='+(stop?0:1)+(stop?'':'&kind='+kind)).then(r=>r.json()).then(show);
}
document.getElementById('aud').onclick=function(e){e.preventDefault();armSound();go('audio');};
document.getElementById('rec').onclick=function(e){e.preventDefault();armSound();go('av');};
document.getElementById('ref').onclick=function(e){
  e.preventDefault();
  armSound();
  fetch('/record').then(r=>r.json()).then(function(j){if(j&&j.mode==='av')show(j);else liveOn();});
};
document.getElementById('dl').onclick=function(e){
  e.preventDefault();
  var note=document.getElementById('note');
  note.textContent='saving';
  fetch('/snap.jpg').then(function(r){
    if(!r.ok)throw new Error('snap');
    var name='pi.jpg';
    var cd=r.headers.get('Content-Disposition')||'';
    var m=cd.match(/filename="([^"]+)"/);
    if(m)name=m[1];
    return r.blob().then(function(b){return {b:b,name:name};});
  }).then(function(got){
    var a=document.createElement('a');
    a.href=URL.createObjectURL(got.b);
    a.download=got.name;
    document.body.appendChild(a);
    a.click();
    a.remove();
    if(!rec)note.textContent='';
  }).catch(function(){note.textContent='no frame';});
};
armSound();
fetch('/record').then(r=>r.json()).then(show);
