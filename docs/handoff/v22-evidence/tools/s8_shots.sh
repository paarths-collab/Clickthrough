set -e
PY=../ci20/bvenv/bin/python
UI=<scratch>/v22-evidence/ui/
S=$PWD
run() { echo "== $1 $2"; $PY shot.py $S/$1/.clickthrough/runs/graph.html $UI$2- "$3"; }
run checkout checkout '[["snap","01-default"],["click","[data-layer=journeys]"],["click","[data-layer=apis]"],["click","[data-layer=effects]"],["click","[data-layer=requirements]"],["click","[data-layer=evidence]"],["wait",200],["snap","02-expanded-layers"]]'
run checkout checkout '[["click","#t-first"],["wait",200],["snap","03-first-confirmed-failure-panel"]]'
run checkout checkout '[["eval","(function(){var s=document.getElementById(\"requirement\");s.selectedIndex=1;s.dispatchEvent(new Event(\"change\"));return s.options[1].text})()"],["wait",200],["snap","04-requirement-trace-R12"]]'
run checkout checkout '[["eval","(function(){var s=document.getElementById(\"journey\");s.selectedIndex=1;s.dispatchEvent(new Event(\"change\"));return s.options[1].text})()"],["wait",200],["snap","05-journey-F4"]]'
run checkout checkout '[["click","#t-missing"],["wait",200],["snap","06-missing-coverage"]]'
run checkout checkout '[["click","#t-impact"],["wait",200],["snap","07-impact"]]'
run checkout checkout '[["click","#t-first"],["wait",100],["eval","[].slice.call(document.querySelectorAll(\"#panel button\")).filter(function(x){return x.textContent.indexOf(\"contradicts\")>=0})[0].click()"],["wait",200],["snap","08-edge-panel"]]'
run sample-app-hard hard '[["snap","01-default"],["fill","#q","ticket"],["wait",200],["snap","02-search-ticket"],["click","#results button"],["wait",200],["snap","03-search-selected"]]'
run sample-app-hard hard '[["click","[data-layer=journeys]"],["click","[data-layer=surfaces]"],["click","[data-layer=apis]"],["click","[data-layer=effects]"],["wait",200],["snap","04-expanded-layers"],["click","#t-table"],["wait",200],["snap","05-table-view"]]'
run hard-changed hard-changed '[["snap","01-default-stale"],["click","#t-impact"],["wait",200],["snap","02-impact-of-change"]]'
run sample-app sample-app '[["snap","01-default"]]'
run large large '[["snap","01-capped-default"],["click","#hidden button"],["wait",200],["snap","02-draw-50-more"]]'
