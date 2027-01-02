"""Build a local-only comparison page. Persist allocation before rendering and never fill ballots."""
import json
import secrets
from .p35_rollback import OUT
from .p35_story import BLIND


def build(root=OUT, panel=BLIND, *, second=False):
    key = root / "blind-key.json"
    if not key.exists():
        order = list(panel)
        sides = ["B","C"]*3
        rng = secrets.SystemRandom()
        rng.shuffle(order)
        rng.shuffle(sides)
        with key.open("x",encoding="utf8") as f:
            json.dump(list(zip(order,sides)),f)
    allocation = json.loads(key.read_text(encoding="utf8"))
    assert sorted(n for n,_ in allocation) == sorted(panel)
    assert sorted(s for _,s in allocation) == ["B"]*3 + ["C"]*3
    data = []
    for n, first in allocation:
        pairs = []
        for turn in range(1,7):
            versions = []
            for arm in (first,"C" if first=="B" else "B"):
                path = root/"dialogues"/f"{n:02}-{arm}-{turn}.json"
                row = json.loads(path.read_text(encoding="utf8"))
                if not row["ok"]:
                    raise ValueError(f"Invalid receipt: {path.name}")
                versions.append(row)
            assert versions[0]["message"] == versions[1]["message"]
            pairs.append([versions[0]["message"], *(r["reply"] for r in versions)])
        data.append(pairs)
    payload = json.dumps(dict(pairs=data, order=[int(s=="B") for _,s in allocation]),
                         ensure_ascii=False).replace("<", r"\u003c")
    path = root/"小星-匿名对照.html"
    page = PAGE
    if second:
        page = (page.replace("xiaoxing-p35-", "xiaoxing-p35-r02-")
                    .replace("小星-我的选择.json", "小星-第二轮选择.json")
                    .replace("小星 · 对话体验", "小星 · 第二轮对话体验"))
    path.write_text(page.replace("__PAYLOAD__",payload), encoding="utf8")
    print(path)


PAGE = """<!doctype html>
<html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>小星 · 对话体验</title>
<style>
*{box-sizing:border-box}body{margin:0;background:#111728;color:#eef3ff;font:16px/1.75 system-ui,"Microsoft YaHei",sans-serif}
main{max-width:1020px;margin:auto;padding:26px 4vw 72px}h1{font-size:26px;margin:0}h2{font-size:19px}
header,nav,.pair{display:flex;gap:14px;align-items:center}header,nav{justify-content:space-between;flex-wrap:wrap}
small,p{color:#bdcbe5}progress{accent-color:#96d6dd;width:100%;height:7px}
.pair{align-items:stretch}.pair>*{width:50%;padding:16px 18px;background:#202b43;border-radius:15px;white-space:pre-wrap;overflow-wrap:anywhere}
.pair>*+*{background:#2a2945}b{color:#b9e4ff;font-size:13px;display:block}section{margin:26px 0}
h3{text-align:center;font-weight:500;font-size:16px}button,textarea{color:inherit;font:inherit;border:1px solid #526289;background:#202b43;border-radius:10px;padding:8px 14px}
button{cursor:pointer}button:disabled{opacity:.42;cursor:default}button[aria-pressed=true],#lock:not(:disabled){background:#b9e4ff;color:#14203c}
textarea{display:block;resize:vertical;width:100%;min-height:100px;margin:14px 0}#options{display:flex;gap:8px;flex-wrap:wrap}
#result{color:#b9e4ff}footer{border-top:1px solid #465171;padding-top:20px;margin-top:24px}
@media(max-width:600px){body{font-size:14px}.pair{gap:6px}.pair>*{padding:10px}button{padding:7px 10px}}
</style>
<main><header><h1>小星 · 对话体验</h1><small id="state"></small></header><progress max="6" value="0"></progress>
<p>每组是同一段对话的两种回应。左右顺序会随组别变化。按自己的感受选，可以分几次看完。</p>
<div id="rows"></div>
<h2>明天打开聊天，你更希望遇见哪一个小星？</h2>
<div id="options"></div>
<label for="notes">哪句话让你觉得被理解，或还要再解释？有没有意料之外的看法？想离开时哪边更安心？</label>
<textarea id="notes" placeholder="可以只记一句，也可以留空。"></textarea>
<nav><button id="prev">上一组</button><button id="next">下一组</button></nav>
<footer><nav><button id="save">导出我的记录</button><button id="lock">锁定 6 组选择并揭晓</button></nav>
<p id="result" role="status"></p><small id="storage">只在当前浏览器保存，不会上传或写入聊天。锁定后无法修改。</small></footer></main>
<script>
const data=__PAYLOAD__, get=id=>document.getElementById(id), labels=['左边','右边','一样喜欢','都不合适'];
const key='xiaoxing-p35-'+data.order.join('')+data.pairs[0][0][0];
let s={page:0,choices:Array(6).fill(null),notes:Array(6).fill(''),locked:false};
function unavailable(){get('storage').textContent='当前环境不能自动保存。关闭前请导出记录。'}
try{const raw=localStorage.getItem(key);if(raw)s=JSON.parse(raw)}catch{unavailable()}
function persist(){try{localStorage.setItem(key,JSON.stringify(s))}catch{unavailable()}}
function el(tag,txt){const a=document.createElement(tag);a.textContent=txt;return a}
function draw(){
 const n=s.page,count=s.choices.filter(c=>c!==null).length;
 get('state').textContent='第 '+(n+1)+' / 6 组 · 已选 '+count+' 组';
 document.querySelector('progress').value=count;
 get('rows').replaceChildren();
 data.pairs[n].forEach(([q,l,r],i)=>{
   const row=el('section','');row.append(el('h3','知夏　'+q));
   const pair=el('div','');pair.className='pair';
   [l,r].forEach((txt,j)=>{const item=el('div','');item.append(el('b',labels[j]),document.createTextNode(txt));pair.append(item)});
   row.append(pair);get('rows').append(row)
 });
 get('options').replaceChildren();
 labels.forEach((v,i)=>{const b=el('button',v);b.disabled=s.locked;b.setAttribute('aria-pressed',String(s.choices[n]===i));b.onclick=()=>{s.choices[n]=i;persist();draw()};get('options').append(b)});
 get('notes').value=s.notes[n];get('notes').disabled=s.locked;
 get('prev').disabled=n===0;get('next').disabled=n===5;get('lock').disabled=count!==6||s.locked;
 if(s.locked){let wins=0,old=0;s.choices.forEach((v,i)=>{if(v<2){if(v===data.order[i])wins++;else old++}});
 get('result').textContent='新版获选 '+wins+' 组，旧版获选 '+old+' 组，一样喜欢 '+s.choices.filter(v=>v===2).length+' 组，都不合适 '+s.choices.filter(v=>v===3).length+' 组。本组新版在'+labels[data.order[n]]+'。'}
}
get('notes').oninput=()=>{s.notes[s.page]=get('notes').value;persist()};
function move(d){s.page+=d;persist();draw();window.scrollTo(0,0)}
get('prev').onclick=()=>move(-1);get('next').onclick=()=>move(1);
get('lock').onclick=()=>{if(confirm('确认锁定全部选择并揭晓版本？')){s.locked=true;persist();draw()}};
get('save').onclick=()=>{const a=el('a','');const rows=s.choices.map((v,i)=>({group:i+1,choice:labels[v]||null,note:s.notes[i],candidate:s.locked?labels[data.order[i]]:undefined}));a.href=URL.createObjectURL(new Blob([JSON.stringify({locked:s.locked,rows},null,2)],{type:'application/json'}));a.download='小星-我的选择.json';a.click();setTimeout(()=>URL.revokeObjectURL(a.href),1000)};
draw()
</script></html>"""

if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--round-two", action="store_true")
    if parser.parse_args().round_two:
        build(OUT/"round02", range(1,7), second=True)
    else:
        build()
