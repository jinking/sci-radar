#!/usr/bin/env python3
"""Fail-closed, local-only SCI Radar release projection. Never publishes or writes Store."""
import argparse, collections as c, csv, hashlib, json, pathlib, re, unicodedata, urllib.parse as U
import yaml
from g11_policy import apply_value_gate, source_merge
Path=pathlib.Path
KEY={'entities':'entity_id','studies':'study_id','facts':'fact_id','evidence':'evidence_id','relations':'relation_id','events':'event_id','conflicts':'conflict_id','cases':'case_id'}
MODELS=tuple(KEY)
RISK=re.compile(r'case[-_][a-z0-9]|(?:^|[^a-z])(?:patient|subject|participant)[-_ #]+(?:id|[a-z]?\d{1,3}\b)|患者[甲乙丙丁]|患者\s*[a-z]\b|\b(?:date of birth|patient-specific|age[ :]+\d{1,3}|\d{1,3}[- ]year[- ]old|mrn|passport|ssn|access.token|api.key|authorization|password)\b|\d{1,3}\s*岁|[\w.+-]+@[\w.-]+\.[a-z]{2,}|(?:ftp|https?|file)\s*:|(?:^|[/ ])(?:store|snapshots|backup|private|runs)/|[<>\x00-\x1f]|\b1[3-9]\d{9}\b|\bsk-[A-Za-z0-9]{12,}|(?:x-amz-|eyJ[a-z0-9_-]{30,})',re.I)
SINGULAR=re.compile(r'单例|个案|病例报告|同一例|首例|一名|一例|单病例|\b(?:case (?:report|study)|single (?:case|patient|participant)|patient case)\b',re.I)
RESTR=r'(?:lookup|pending|restricted|withheld)'
ID=re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{1,100}$')
DT=re.compile(r'^\d{4}(?:-\d\d(?:-\d\d(?:T\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d))?)?)?$')
PUBLIC_HOST={
 'clinicaltrials.gov':r'/study/NCT\d{8}/?', 'pubmed.ncbi.nlm.nih.gov':r'/\d{4,9}/?', 'pmc.ncbi.nlm.nih.gov':r'/articles/PMC\d+/?',
 'jrct.mhlw.go.jp':r'/(?:latest-detail|study-detail)/jRCT[A-Za-z0-9]+/?',
 'doi.org':r'/10\.\d{4,9}/[A-Za-z0-9._()/;-]{1,160}',
 'www.nature.com':r'/articles/[A-Za-z0-9.-]{6,80}/?',
 'www.mdpi.com':r'/\d{4}-[0-9X]{4}/\d{1,3}/\d{1,3}/\d{1,5}/?',
 'www.nejm.org':r'/doi/(?:full/)?10\.\d{4,9}/[A-Za-z0-9.-]+',
 'www.frontiersin.org':r'/journals/[a-z-]+/articles/10\.\d{4,9}/[A-Za-z0-9.-]+/(?:full|abstract)',
 'www.pnas.org':r'/doi/(?:abs/|full/)?10\.\d{4,9}/[A-Za-z0-9.-]+',
 'www.medrxiv.org':r'/content/10\.\d{4,9}/[a-zA-Z0-9.]+(?:v[0-9]+)?(?:\.full)?/?',
 'www.researchsquare.com':r'/article/rs-\d+/v\d+/?',
 'www.clinicaltrialsregister.eu':r'/ctr-search/trial/\d{4}-\d{6}-\d{2}/[A-Z]{2}/?',
 'ensaiosclinicos.gov.br':r'/(?:rg|trial)/RBR-[a-z0-9]+/?',
 'www.ema.europa.eu':r'/en/medicines/[a-z0-9/_-]{6,140}',
 'www.novagotherapeutics.com':r'/sprout-trial/?','www.keio.ac.jp':r'/en/press-release/\d{8}-press-\d+/?',
 'www.pmda.go.jp':r'/[a-zA-Z0-9/_-]{4,140}(?:\.html)?','www.nmpa.gov.cn':r'/[a-zA-Z0-9/_-]{4,140}\.html',
 'www.sec.gov':r'/Archives/edgar/data/\d+/\d+/[a-zA-Z0-9_-]+\.htm','www.accessdata.fda.gov':r'/[^?#\s%]+', 
}
PUBLIC_QUERY={
 ('center6.umin.ac.jp','/cgi-open-bin/ctr_e/ctr_view.cgi'):('recptno',r'R\d{9}'),
 ('www.chictr.org.cn','/showproj.html'):('proj',r'\d{3,10}'),
 ('www.chictr.org.cn','/showprojen.aspx'):('proj',r'\d{3,10}'),
 ('www.chictr.org.cn','/showprojEN.html'):('proj',r'\d{3,10}'),
 ('www.chinadrugtrials.org.cn','/clinicaltrials.searchlistdetail.dhtml'):('id',r'[0-9a-f]{32}'),
}
# Exact byte strings protected by structural assertions and local review. No generic raw excerpt pipeline.
OUTCOME={
 'not_statistically_significant','未见显著组间差异','UEMS change at 6m: 1.37 (95% CI -1.44 to 4.18, no significant difference)',
 'Phase 1（注册 PHASE1；申办方细分 Phase 1b）','Phase 1–2','Phase 1','无；外部历史对照只作探索性背景',
 '所报告中期随访未检测到肿瘤或移植物归因不良事件',
}
COHORT_N={'planned_enrollment','screened_count','enrolled_count','treated_count','completed_followup_count','completed_12_month_count','safety_analysis_count','efficacy_analysis_count','randomized_count','primary_endpoint_analysis_count','paper_cohort_count','publication_participant_count','one_year_neurological_analysis_count','assigned_in_paper_count'}
PHASE_IDS={'publication_phase_label','registry_phase_label','clinical_stage','concurrent_comparator','efficacy_outcome','primary_outcome_between_group_difference','between_group_efficacy','long_term_oncologic_observation'}
DATE_IDS={'actual_completion_date','registry_completion_date','registry_last_update_date','registry_primary_completion','registry_reported_research_start','registry_results_posting_date','registry_study_completion','registry_study_start'}
ROLE={'临床试验参与中心','临床试验申办方','产品研发方','联合研究方','外部参考研究','研究主导方','通讯作者所属团队','归属待核验','研究负责人','技术授权方'}
RELATION_LABELS={'technical_predecessor_distinct_trial':'技术前序（独立试验）','technical_successor_distinct_trial':'技术后续（独立试验）'}
PUBT={'original_registry','original_paper','regulatory_file','institutional_announcement','preprint'}
PFIELDS={
 'entities':'entity_id entity_type canonical_name_zh canonical_name_en aliases external_ids country_region baseline_ref technology_tags lifecycle_status source_updated_at last_verified_at last_event_at organization_scope legal_name_original parent_organization',
 'studies':'study_id study_type title external_ids related_study_ids related_study_links identity_status condition population design interventions sample_size status fact_ids event_ids endpoints',
 'facts':'fact_id revision subject_ref predicate value value_state unit context effective_at verification_status fact_evidences measurement_conditions',
 'evidence':'evidence_id raw_availability source_url source_type source_date locator access_status verified_at external_ids content_evidence_type',
 'relations':'relation_id from_ref to_ref relation_type entity_role evidence_ids attribution_status valid_from valid_to source_original_label source_locator source_version locator role_boundary',
 'events':'event_id event_type title occurred_at time_precision detected_at primary_entity_id related_entity_ids study_id fact_ids evidence_ids verification_status',
 'conflicts':'conflict_id target_ref conflict_field claims evidence_ids status reviewed_at',
 'cases':'',
}
STRICT={
 'entities':{'external_ids':{'scheme','value','match_status'},'baseline_ref':{'version'}},
 'studies':{'external_ids':{'scheme','value','match_status'},'related_study_links':{'study_id','relation'},'population':{'species','injury_stage','ais','neurological_level'},'design':{'phase','allocation','masking','comparator','intervention_model','interventionModel'},'sample_size':{'planned','enrolled','treated','completed','efficacy_analysis','safety_analysis'},'status':{'registered','recruitment','results'}},
 'facts':{'fact_evidences':{'evidence_id','source_support_status','verified_at'},'context':set(),'measurement_conditions':set()},
 'evidence':{'external_ids':{'scheme','value','match_status'},'locator':{'section','page','table','figure','paragraph'}},
 'conflicts':{'claims':{'claim_value','source_type','evidence_id'}},
 'relations':{'locator':{'section','field'}},
}
def h(data):return hashlib.sha256(data).hexdigest()
def clean(v):
 return unicodedata.normalize('NFKC',str(v)).translate(dict.fromkeys(map(ord,'\u200b\u200c\u200d\u2060\ufeff\u202a\u202b\u202c\u202d\u202e'),None))
def text(v,limit=220):
 if not isinstance(v,str):return None
 q=clean(v)
 if not q or len(q)>limit or RISK.search(q) or re.search(r'\[[^\]]+\]\(|[|\x60]|!\[',q):return None
 # Return the original safe spelling, after checking canonical form for hidden syntax.
 if any(unicodedata.category(a)=='Cf' for a in v):return None
 return v.strip()
def url(v):
 if not isinstance(v,str) or len(v)>300 or re.search(r'[%\\\\\s]',v):return None
 try:
  p=U.urlsplit(v)
  if p.scheme!='https' or p.username or p.password or p.port or p.fragment or p.netloc!=p.hostname:return None
  core=(p.hostname,p.path)
  if p.query:
   target=PUBLIC_QUERY.get(core)
   if not target:return None
   k,r=target
   return v if re.fullmatch(k+'='+r,p.query) else None
  if p.hostname in PUBLIC_HOST and re.fullmatch(PUBLIC_HOST[p.hostname],p.path) and not re.search(r'(?i)patient|case[-_]|secure|download|\.\.',p.path):return v
 except ValueError:pass
 return None
def dt(v):return str(v) if v is not None and DT.fullmatch(str(v)) else None
def dtish(v):return dt(v) or (text(v,75) if isinstance(v,str) and re.match(r'^20\d\d-\d\d-\d\d[（(]',v) else None)
def token(v):return text(v,100) if isinstance(v,str) and re.fullmatch(r'[A-Za-z0-9_./ -]{1,78}',v) else None
def stable(v):return v if isinstance(v,str) and ID.fullmatch(v) and not RISK.search(v) and not SINGULAR.search(v) else None
def field(model,p):
 a=p[0]
 if a not in PFIELDS[model].split():return 'C'
 sk=STRICT.get(model,{}).get(a)
 tail=[x for x in p[1:] if isinstance(x,str)]
 if tail and (sk is None or tail[0] not in sk or len(tail)>1):return 'C'
 if a in KEY.values() and len(p)==1:return 'A'
 return 'B'
def walk(v,path=()):
 if isinstance(v,dict):
  for k,vv in v.items():yield from walk(vv,(*path,k))
 elif isinstance(v,list):
  if not v:yield path,v
  for i,vv in enumerate(v):yield from walk(vv,(*path,i))
 else:yield path,v
def tidy(d):return {k:v for k,v in d.items() if v not in (None,[],{})}
def ids(x):
 out=[]
 for ex in x or []:
  if not isinstance(ex,dict):continue
  sc=ex.get('scheme',''); v=ex.get('value')
  if isinstance(v,str) and (sc,v)==('DOI',v) and url('https://doi.org/'+v):pass
  elif not isinstance(v,str) or not re.fullmatch(r'(?i)(?:NCT\d{8}|\d{5,9}|PMC\d{5,9}|jRCT[A-Za-z0-9]{8,16}|UMIN\d{9}|CTR\d{8}|ChiCTR\d{10}|RBR-[A-Za-z0-9]+|\d{4}-\d{6}-\d{2}|ISRCTN\d+|IRCT\d+[a-z0-9]+)',v):continue
  out.append(tidy(dict(scheme=token(sc),value=v,match_status=token(ex.get('match_status')))))
 return out
def number(v):return v if type(v) in (int,float) and abs(v)<10**10 else None
def metric_label(p):
 # Generic clinical measurement categories, never republish source endpoint prose/protocol.
 s=clean(p).lower()
 rules=[(r'safety|adverse|不良|安全','安全性与不良事件'),(r'isncsci|uems|ais | motor score|神经学','标准化神经功能'),(r'grasp|prehension|gr ass|upper extremity|upper limb|上肢|pinch|hand','上肢/手功能'),(r'gait|walk|ambulation|step|6mwt|10mwt|步行','步行/步态功能'),(r'bladder|urodyn|autonomic dysreflexia|detrusor|尿动力','泌尿/自主神经功能'),(r'oxygen|呼吸','呼吸/代谢'),(r'standing|balance|sit |tibial|骨','姿势、平衡或肌骨'),(r'satisfaction|don/doff|usability|usab','可用性与训练负担'),(r'muscle|emg|signal|stimulation site','神经肌肉反应')]
 return next((x for r,x in rules if re.search(r,s)),'已登记终点（发布版仅保留来源定位）')
def duration(v):
 s=clean(v).lower()
 pts=re.findall(r'\b(\d{1,3})\s*(day|week|month|year)s?\b',s)
 pts+=re.findall(r'(\d{1,3})\s*(天|周|月|年)',s)
 return '; '.join(dict.fromkeys(a+' '+b for a,b in pts)) or None
def fmt(v):return json.dumps(v,ensure_ascii=False) if not isinstance(v,str) else v
def read(base):
 db={}
 for m,key in KEY.items():
  rows={}
  for p in sorted((base/'store'/m).glob('*.yaml')):
   d=yaml.safe_load(p.read_bytes()); i=d[key]
   if not isinstance(i,str) or i!=p.stem or i in rows:raise ValueError((m,i))
   rows[i]=d
  db[m]=rows
 return db
def decisions(db,up_anchor=True):
 allr={i:(m,d) for m,rows in db.items() for i,d in rows.items()}
 cases=set(db['cases']); cs_st={x.get('study_id') for x in db['cases'].values()}-{None}
 case_f={f for x in db['cases'].values() for f in x.get('fact_ids',[])}
 case_ev={e for x in db['cases'].values() for e in x.get('evidence_ids',[])}
 for i,x in db['facts'].items():
  if x['subject_ref'] in cases or i in case_f or not stable(i) or SINGULAR.search(x['predicate']) or re.search(r'(?:postop|individual|case_|participant_level|neuro_level|day_360|year_3_active_grasp)',x['predicate']):
   case_f.add(i);case_ev|={q['evidence_id'] for q in x['fact_evidences']}
 for i,x in db['events'].items():
  if x.get('case_id') or re.search(r'case_followup|first_patient',x['event_type']):
   case_ev|=set(x['evidence_ids']) if x.get('case_id') else set()
 for i,x in db['evidence'].items():
  if not stable(i) or x.get('provenance_group_id') in cases or SINGULAR.search(str(x.get('locator',{}))) or re.search(r'CASE[-_]',str(x.get('raw_id')),re.I):
   case_ev.add(i)
 # Do not emit the private shared relation graph. Alias screen for all free textual fields.
 # Explicit names from a Case must never reach a publishable file, even if the study is public.
 aliases=set()
 for x in db['cases'].values():
  for a in x.get('aliases',[]) or []:
   if isinstance(a,str) and len(a.strip())>=4 and not re.search(r'[\d]|研究|项目|试验|公开|队列|首例|随访|患者|受试|志愿|病例|未披露|unknown|undisclosed|anonymous|participant|study|trial|cohort|case',a,re.I):aliases.add(clean(a).casefold())
 def safe(v,n=220):
  t=text(v,n)
  if t and not any(a in clean(t).casefold() for a in aliases):return t
  return None
 deny={i:'restricted_case' for i in cases}|{i:'case_associated_fact' for i in case_f}|{i:'case_associated_evidence' for i in case_ev}
 registry={i:any(e['scheme'] in {'NCT','jRCT','UMIN','ChiCTR','EudraCT','CTR','ReBEC','IRCT','ISRCTN'} for e in ids(x['external_ids'])) for i,x in db['studies'].items()}
 low=set()
 for i,x in db['studies'].items():
  n=[v for k,v in x['sample_size'].items() if k in ('enrolled','treated','completed','safety_analysis','efficacy_analysis') and type(v)==int]
  if i in cs_st or SINGULAR.search(str(x['title'])) or (n and max(n)<5):low.add(i)
 for x in db['facts'].values():
  if x.get('predicate') in ('enrolled_count','treated_count','poc_case_sample_size','paper_cohort_count','publication_participant_count') and type(x.get('value'))==int and 0<x['value']<5 and x.get('verification_status') in ('verified','partially_verified'):
   if db['studies'].get(x['subject_ref'],{}).get('study_type') in ('clinical_trial','observational_clinical'):low.add(x['subject_ref'])
 for i,(m,x) in allr.items():
  if i in deny:continue
  if not stable(i) or not safe(i):deny[i]='unsafe_identifier'
  elif m=='relations' and (x['from_ref'] in cases or x['to_ref'] in cases or x['relation_type']=='references_case'):deny[i]='case_backlink'
  elif m=='events' and (x.get('case_id') or x.get('event_type') in {'case_followup_reported','first_patient_implanted','first_patient_dosed','clinical_followup'}):deny[i]='case_or_individual_timing'
  elif m=='conflicts' and x['target_ref'] in cases:deny[i]='case_conflict'
  elif m=='evidence' and (x.get('source_type')=='internal_summary' or 'internal' in str(x.get('access_status')) or not url(x.get('source_url')) or x.get('source_type') not in PUBT):
   # Restricted references not reproduced; factual status survives with explicit source limits.
   deny[i]='not_allowlisted_public_source_or_internal_metadata'
 out={m:{} for m in KEY}
 def ref(i):return i if isinstance(i,str) and i in allr and i not in deny else None
 def refs(xs):return sorted(set(i for i in (xs or []) if ref(i)))
 def study_links(xs):
  links=[]
  for z in xs or []:
   sid=z.get('study_id') if isinstance(z,dict) else z
   relation=z.get('relation') if isinstance(z,dict) else 'related'
   if ref(sid) and token(relation):links.append({'study_id':sid,'relation':token(relation)})
  return sorted(links,key=lambda q:(q['relation'],q['study_id']))
 def restricted(xs):return 'limited' if any(not ref(i) for i in (xs or [])) else None
 def evidence(x):return refs(x.get('evidence_ids'))
 def safetext(v,n=180):
  s=safe(v,n);return s if s and not SINGULAR.search(s) else None
 for i,(m,x) in allr.items():
  if i in deny:continue
  o={KEY[m]:i}
  if m=='entities':
   o.update({k:safe(x.get(k),120) for k in ('entity_type','canonical_name_zh','canonical_name_en','country_region','lifecycle_status','organization_scope','legal_name_original','parent_organization')})
   o['technology_tags']=[v for t in x['technology_tags'] if (v:=safetext(t,120))]
   o['aliases']=[v for t in x['aliases'] or [] if (v:=safetext(t,120))]
   for k in ('source_updated_at','last_verified_at','last_event_at'):o[k]=dtish(x.get(k))
   v=x['baseline_ref'].get('version') if x.get('baseline_ref') else None
   o['baseline_ref']={'version':token(v),'access':'restricted_original','reading_layer':'summarized_background_not_verified_fact'}
  elif m=='studies':
   small=i in low
   o.update(study_type=token(x['study_type']),identity_status=token(x['identity_status']),condition=token(x['condition']),title=safetext(x['title'],240) if (not small or registry[i]) else None,external_ids=ids(x['external_ids']) if (not small or registry[i]) else [],related_study_ids=refs([z.get("study_id") if isinstance(z,dict) else z for z in x["related_study_ids"]]),related_study_links=study_links(x["related_study_ids"]))
   if not o['title']:o['title']='研究标题在此发布层受限'
   d=x['design']; pop=x['population']
   o['population']=tidy(dict(species=token(pop.get('species')),injury_stage=None if small else safetext(pop.get('injury_stage'),55)))
   o['design']=tidy({k:safetext(d.get(k),110) for k in ('phase','allocation','masking','comparator','intervention_model','interventionModel') if not small or k=='phase' or registry[i]})
   o['interventions']=[v for t in x['interventions'] or [] if (v:=safetext(t,135))] if not small else []
   o['endpoints']= sorted({metric_label(v) for v in (x.get('endpoints') or [])}) if not small or registry[i] else []
   o['status']=tidy(dict(registered=dt(x['status'].get('registered')) if not small or registry[i] else None,recruitment=safetext(x['status'].get('recruitment'),70),results=safetext(x['status'].get('results'),105) if not small else None))
   if i=='STD-NCT07964788' and x['status'].get('registry_updated_at')=='2026-12-07' and o['status'].get('recruitment')=='RECRUITING':
    o['status']['registry_updated_at']=dt(x['status']['registry_updated_at'])
   o['fact_ids']=refs(x['fact_ids']);o['event_ids']=refs(x['event_ids'])
   o['reference_access']=restricted([*x['fact_ids'],*x['event_ids'],*[z.get('study_id') if isinstance(z,dict) else z for z in x['related_study_ids']]])
   o['privacy_profile']='limited_cohort_projection' if small else 'aggregate_projection'
   o['sample_size']={} # rebuilt from released, verified, authorized Fact below
  elif m=='facts':
   subject=x['subject_ref']; small=subject in low
   if not ref(subject):deny[i]='subject_not_published';continue
   rel=[tidy(dict(evidence_id=e['evidence_id'],source_support_status=safe(e.get('source_support_status'),28),verified_at=dt(e.get('verified_at')))) for e in x['fact_evidences'] if ref(e['evidence_id'])]
   public=any(db['evidence'][e['evidence_id']]['source_type'] in {'original_registry','original_paper','regulatory_file'} for e in rel)
   o.update(subject_ref=subject,predicate=token(x['predicate']),revision=x['revision'],verification_status=token(x['verification_status']),value_state=token(x['value_state']),effective_at=dt(x['effective_at']) if not small or registry.get(subject) else None,unit=safe(x['unit'],55),evidence=rel,evidence_access=restricted([ee['evidence_id'] for ee in x['fact_evidences']]))
   v=x.get('value'); kind=x['predicate']; value=None
   if (x.get('current_projection') or {}).get('eligible') is False:
    o['value_access']='not_reported_in_current_registry'
    o['current_projection_eligible']=False
   elif x['verification_status']=='pending' or x['value_state']=='Pending':o['value_access']='pending_not_projected'
   elif x['verification_status'] in ('isolated_non_sci','isolated_preclinical'):o['value_access']='isolated_not_projected'
   elif public and (not small or registry.get(subject)):
    if v in ('NA','NR'):value=v
    elif kind in PHASE_IDS and isinstance(v,str) and v in OUTCOME:value=v
    elif kind in DATE_IDS and dt(v):value=dt(v)
    elif kind in COHORT_N and type(v)==int and 0<=v<1000000:value=v
    elif kind=='primary_endpoint_1_registered' and isinstance(v,str) and all(e['source_support_status']!='Pending' for e in rel):
     value=metric_label(v);o['scheduled_window']=duration(v) if not small else None
    elif kind in {'original_interventional_umin_identifier','linked_followup_registry'} and isinstance(v,str) and re.fullmatch(r'UMIN\d{9}',v):value=v
    elif kind=='recruitment_status' and isinstance(v,str) and re.fullmatch(r'(?i)[a-z_ ]{3,34}',v):value=v
    elif type(v) in (int,float) and not small and x['verification_status']=='verified' and re.search(r'(?:_count|_rate|_change|_mean|p_value| adverse |event_total|adverse_events(?:_\w+)?)$',kind) and not re.search(r'(?:organoid|laboratory|technique|procedure|case|individual|preclin|median_successful_robotic_task|^baseline_)',kind):value=number(v)
    elif subject=='STD-JRCTA031190228' and kind in {'all_adverse_events_52wk','possibly_research_related_adverse_events_registry','serious_adverse_events_52wk','graft_attributed_adverse_events_52wk','isncsci_motor_change_median_52wk'}:value=number(v)
    o['value_access']='published_aggregate_or_registered' if value is not None else 'restricted_or_unverified_projection'
   else:o['value_access']='restricted_or_unverified_projection'
   if value is not None:o['value']=value
   # Data dictionaries and notes never use raw narrative. Context is distilled into publication/registration and cohort scope.
   o['scope']=('controlled_registry' if kind.startswith(('registry_','primary_endpoint_','original_interventional_')) else ('reported_outcome_not_generalizable' if kind in PHASE_IDS or re.search('change|efficacy|adverse',kind) else 'see_retained_source'))
  elif m=='evidence':
   link=url(x['source_url']);o.update(source_url=link,source_type=x['source_type'],source_date=dt(x['source_date']),raw_availability=token(x['raw_availability']),access_status=token(x['access_status']),verified_at=dt(x['verified_at']),external_ids=ids(x.get('external_ids')),source_view='public_locator_only_no_excerpt_or_fulltext')
   loc=x.get('locator') or {}
   if isinstance(loc,dict):
    # Sensitive source excerpts and prose locators are not needed to preserve navigability.
    o['locator']=tidy({k:str(v) for k,v in loc.items() if k in ('page','table','figure','paragraph') and re.fullmatch(r'[0-9a-zA-Z– -]{1,22}',str(v))})
    label=str(loc.get('section',''))
    terms=[(r'result|结局|结果','结果'),(r'method|design|设计','方法与试验设计'),(r'sponsor|申办|site|站点','研究角色与中心'),(r'safety|安全|adverse','安全性'),(r'registration|登记|registry','登记字段'),(r'abstract|摘要','摘要')]
    o['section_tags']=[t for rexp,t in terms if re.search(rexp,label,re.I)]
  elif m=='relations':
   if not(ref(x['from_ref']) and ref(x['to_ref'])):deny[i]='endpoint_not_published';continue
   o.update(from_ref=x['from_ref'],to_ref=x['to_ref'],relation_type=token(x['relation_type']),entity_role=x['entity_role'] if x.get('entity_role') in ROLE else None,attribution_status=token(x['attribution_status']),valid_from=dt(x['valid_from']),valid_to=dt(x['valid_to']),evidence_ids=evidence(x),evidence_access=restricted(x['evidence_ids']))
  elif m=='events':
   ck=[x.get('primary_entity_id'),x.get('study_id'),*x.get('related_entity_ids',[])]
   if not refs(ck):deny[i]='no_safe_subject';continue
   free=safetext(x['title'],150) if evidence(x) and x['event_type'] not in {'clinical_update','clinical_followup'} and x.get('study_id') not in low else None
   o.update(event_type=token(x['event_type']),title=free or '研究/监管事项（见类型与安全证据）',occurred_at=dt(x['occurred_at']) if x.get('study_id') not in low else (dt(x['occurred_at']) if x['event_type'] in ('paper_published','publication','trial_registered') else None),time_precision=token(x['time_precision']) if x.get('study_id') not in low or x['event_type'] in ('paper_published','publication','trial_registered') else None,detected_at=dt(x['detected_at']),primary_entity_id=ref(x['primary_entity_id']),related_entity_ids=refs(x['related_entity_ids']),study_id=ref(x.get('study_id')),fact_ids=refs(x['fact_ids']),evidence_ids=evidence(x),verification_status=token(x['verification_status']),evidence_access=restricted(x['evidence_ids']))
  elif m=='conflicts':
   if not ref(x['target_ref']):deny[i]='target_not_published';continue
   o.update(target_ref=x['target_ref'],conflict_field=token(x['conflict_field']),status=token(x['status']),reviewed_at=dt(x['reviewed_at']),evidence_ids=evidence(x),evidence_access=restricted(x['evidence_ids']))
   o['claims']=[tidy(dict(source_type=token(v.get('source_type')),evidence_id=ref(v.get('evidence_id')),claim_value=number(v.get('claim_value')) if x['target_ref'] not in low and ref(v.get('evidence_id')) else None,status='disputed_not_authoritative')) for v in x['claims'] if isinstance(v,dict)]
  out[m][i]=tidy(o)
 # Attach source identity without collapsing authority IDs. Apply value-support policy before indexing.
 for eid,o in out['evidence'].items():
  if (merge:=source_merge(eid,o)):o['source_merge']=merge
 for fid,f in out['facts'].items():
  apply_value_gate(f,db['facts'][fid],out['evidence'],up_anchor)
 # A second pass after all late decisions: no dangling links even for future inputs.
 live={i for m in out for i in out[m]}
 for m in out:
  for i,x in out[m].items():
   for k in ('fact_ids','event_ids','evidence_ids','related_study_ids','related_entity_ids'):
    if k in x and any(z not in live for z in x[k]):x[k]=[z for z in x[k] if z in live];x['reference_access']='limited'
   if 'related_study_links' in x and any(z['study_id'] not in live for z in x['related_study_links']):
    x['related_study_links']=[z for z in x['related_study_links'] if z['study_id'] in live];x['reference_access']='limited'
   for k in ('study_id','primary_entity_id'):
    if k in x and k!=KEY[m] and x[k] not in live:del x[k];x['reference_access']='limited'
   if 'evidence' in x:x['evidence']=[z for z in x['evidence'] if z['evidence_id'] in live]
 for i,d in out['studies'].items():
  d['sample_size']=dict.fromkeys(('planned','enrolled','treated','completed','efficacy_analysis','safety_analysis'))
  # Match actual K3 authoritative numbers before projecting; do not substitute candidate values.
  fld={'planned_enrollment':'planned','enrolled_count':'enrolled','treated_count':'treated','completed_followup_count':'completed','efficacy_analysis_count':'efficacy_analysis','safety_analysis_count':'safety_analysis'}
  for f in out['facts'].values():
   if f['subject_ref']!=i or f.get('verification_status')!='verified' or f.get('value_state')!='numeric_or_text' or f.get('predicate') not in fld:continue
   k=fld[f['predicate']];v=f.get('value')
   if type(v)==int and db['studies'][i]['sample_size'].get(k)==v:d['sample_size'][k]=v
  d['sample_size_source']='verified_fact_and_authoritative_match_only'
 for m in out:
  for i,d in out[m].items():
   for v in text_leaves(d):
    if re.search(r'(^|\b)https:',v): assert url(v)==v,(m,i,'bad url')
    else: assert safe(v,300) is not None,(m,i,'unsafe text')
 return out,deny,aliases
def text_leaves(o):return [v for p,v in walk(o) if isinstance(v,str)]

def jd(path,v):
 path.parent.mkdir(parents=True,exist_ok=True);path.write_text(json.dumps(v,ensure_ascii=False,sort_keys=True,indent=2)+'\n',encoding='utf-8')
def md(path,v):
 path.parent.mkdir(parents=True,exist_ok=True);path.write_text('\n'.join(l.rstrip() for l in v.strip().splitlines())+'\n',encoding='utf-8')
def table(path,header,rows):
 path.parent.mkdir(parents=True,exist_ok=True)
 with path.open('w',encoding='utf-8-sig',newline='') as f:
  w=csv.writer(f);w.writerow(header);w.writerows(rows)
def relpath(m,i):
 return f"{m}/{i}."+('md' if m in ('entities','studies') else 'json')
def refscheck(projected):
 locus={i:m for m,objs in projected.items() for i in objs}
 for m,objs in projected.items():
  for i,x in objs.items():
   for k,v in x.items():
    if v in (None,[],{}):continue
    if k in ('subject_ref','target_ref','from_ref','to_ref','study_id','primary_entity_id') and k!=KEY[m]:
     assert v in locus,(i,k,v)
    if k in ('related_entity_ids','related_study_ids','fact_ids','event_ids','evidence_ids'):
     assert all(q in locus for q in v),(i,k,v)
    if k=='related_study_links':
     assert all(q.get('study_id') in locus and isinstance(q.get('relation'),str) for q in v),(i,k,v)
    if k in ('claims','evidence'):
     assert all('evidence_id' not in q or q['evidence_id'] in locus for q in v),(i,k,v)
 return locus
def render(knowledge,out,bkg,mnf,src_sha,policy_sha):
 # The output has no raw Store compatibility; use the separate locked production archive.
 locus=refscheck(out)
 def l(i,prefix='../',title=None):
  return f'[{title or i}]({prefix+relpath(locus[i],i)})'
 def ls(xs):return '、'.join(l(i) for i in sorted(set(xs))) or '无可同步对象'
 def study_link_text(xs):
  return '；'.join(f"{RELATION_LABELS.get(q['relation'],'相关研究')}：{l(q['study_id'])}" for q in xs) or '无可同步对象'
 def jsonlines(m,record):
  for i,x in record.items():jd(knowledge/relpath(m,i),x)
 for m in ('facts','evidence','relations','events','conflicts'):jsonlines(m,out[m])
 by_sub=c.defaultdict(list); by_q=c.defaultdict(list); by_ev=c.defaultdict(list)
 for i,d in out['relations'].items():
  by_q[d['from_ref']].append((i,d['to_ref'],d))
  by_q[d['to_ref']].append((i,d['from_ref'],d))
 for i,d in out['facts'].items():
  by_sub[d['subject_ref']].append(i)
  linked=(d.get('publication_context') or {}).get('study_ref')
  if linked and linked!=d['subject_ref']:
   assert linked in out['studies'];by_sub[linked].append(i)
 for i,d in out['events'].items():
  for q in set(x for x in [d.get('primary_entity_id'),d.get('study_id'),*d.get('related_entity_ids',[])] if x):by_ev[q].append(i)
 integrity={}
 def brief_fact(i):
  d=out['facts'][i]; val=fmt(d['value']) if 'value' in d else ('当前登记未报告，不等于 0' if d.get('current_projection_eligible') is False else '待核验，不投影' if d['verification_status']=='pending' else '值未同步；不能作结论')
  e=[q['evidence_id'] for q in d.get('evidence',[])]
  row=f"- {l(i)} · `{d.get('predicate','未公开谓词')}`：{val} {d.get('unit','')}。核验：`{d['verification_status']}`；证据：{ls(e)}。"
  pc=d.get('publication_context')
  if not pc:return row
  origin=f"研究：{l(pc['study_ref'])}；" if pc.get('study_ref') else '研究归属未确认；'
  denominator=f"明确分母 {pc['denominator']}；" if 'denominator' in pc else ''
  level='仅部分支持，非确定值。' if d.get('value_certainty')=='source_limited_not_confirmed' else ''
  return row+f" {level}{origin}分析集：{pc['analysis_set']}；{denominator}时间点：{pc['timepoint']}；测量：{pc['measurement_conditions']}。"+' '.join(pc['limits'])

 def evsources(facts,rs=()):
  return sorted({q['evidence_id'] for f in facts for q in out['facts'][f].get('evidence',[])}|{e for _,_,r in rs for e in r.get('evidence_ids',[])})
 def temporal(q,m):
  events=sorted(by_ev[q],key=lambda i:(out['events'][i].get('occurred_at','9999'),i))
  lines=[]
  for i in events:
   x=out['events'][i]
   lines.append(f"- {l(i)} · {x['event_type']} · {x['title']}。发生/公布：{x.get('occurred_at','未披露')}（{x.get('time_precision','未披露')}）；发现：{x.get('detected_at','未披露')}；`{x['verification_status']}`。")
  md(knowledge/f'timelines/{q}.md',f"# {q} 时间线\n\n返回 {l(q)}。公布日和发生日不互代，发现时间不等于核验或发生。\n\n"+('\n'.join(lines) or '没有可发布的事件。'))
 def stat(s):
  return '；'.join(f"{j}：{v if v is not None else '未投影'}" for j,v in s.items())
 def groups(f):
  v=[i for i in f if out['facts'][i]['verification_status']=='verified']
  pn=[i for i in f if out['facts'][i]['verification_status']=='pending']
  rest=[i for i in f if i not in set(v+pn)]
  return v,pn,rest
 def blocks(f):
  vs,ps,rs=groups(f)
  return '\n\n'.join(f"### {name}\n"+ ('\n'.join(brief_fact(i) for i in obj) if obj else '- 无可同步记录。') for name,obj in [('已核实（仍须看适应证与来源）',vs),('待核验（不作为事实值使用）',ps),('部分核实或隔离状态',rs)])
 for i,x in out['studies'].items():
  f=sorted(set(by_sub[i]));r=sorted(by_q[i]);ev=evsources(f,r)
  org='\n'.join(f"- {l(o)}：{d.get('entity_role','角色未确认')}；归属 `{d['attribution_status']}`；{l(ri)}。" for ri,o,d in r if o in out['entities']) or '- 机构归属未同步。'
  ext='、'.join(str(t['scheme'])+' '+t['value'] for t in x.get('external_ids',[]) if t.get('scheme')) or '无可同步公开编号'
  cd=ls([j for j,v in out['conflicts'].items() if v['target_ref']==i])
  temporal(i,'studies')
  md(knowledge/relpath('studies',i),f"""# {x['title']}
  
- Study：`{i}`；类型：`{x['study_type']}`；身份：`{x['identity_status']}`。
- 登记或书目：{ext}。隐私投影：`{x['privacy_profile']}`。
- 对象：{stat(x.get('population',{})) or '此层未同步'}。设计：{stat(x.get('design',{})) or '设计未同步'}。
- 研究状态：{stat(x.get('status',{})) or '未同步'}。关联研究：{study_link_text(x.get('related_study_links',[]))}。
- 研究手段：{'；'.join(x.get('interventions',[])) or '此层未同步'}。已登记终点类别：{'、'.join(x.get('endpoints',[])) or '此层未同步'}。
  
## 样本量和口径
{stat(x['sample_size'])}。仅从与权威值一致的已核实样本 Fact 投影；空缺不代表 0。混合人群不得当作均为 SCI。
  
## 机构角色
{org}
  
## 原子事实
{blocks(f)}
  
## 来源、冲突及时间线
- 可访问原始定位：{ls(ev)}；受限或缺失来源只在授权生产包恢复。
- 争议：{cd}。争议不能作为事实值；注册终点未必有实际结果。
- [研究时间线](../timelines/{i}.md)。
- 研究阶段不等于疗效或获批；如涉及小样本或敏感组合，发布版省略识别线索与个体轨迹。
""")
 for i,x in out['entities'].items():
  background,tech,bound=bkg.get(i,('权威库新主体，安全背景待人工核查。','技术路线见受控标签及登记研究。','暂不投影自由文本背景。'))
  if i in bkg:assert all(text(q,280) and not any(t in clean(q).casefold() for t in aliases_global) for q in (background,tech,bound)),i
  rs=sorted(by_q[i]); studies=[o for _,o,_ in rs if o in out['studies']];studies=sorted(set(studies))
  fs=sorted(set(by_sub[i]+[j for s in studies for j in by_sub[s]]))
  ev=evsources(fs,rs); v,pn,rest=groups(fs)
  conflict=ls([j for j,o in out['conflicts'].items() if o['target_ref'] in {i,*studies}])
  scope='、'.join(x.get('technology_tags',[])) or '见关联研究'
  roles=c.Counter(r.get('entity_role','待核验') for _,o,r in rs if o in out['studies'])
  route='\n'.join(f"- {l(s,title=out['studies'][s]['title'])}：{out['studies'][s].get('design',{}).get('phase','阶段未同步')}，{out['studies'][s].get('status',{}).get('recruitment','招募状态未同步')}；{stat(out['studies'][s]['sample_size'])}。" for s in studies)
  roleline='\n'.join(f"- {l(r)} · {l(o)} · {rr.get('entity_role','无角色字段')} · `{rr['attribution_status']}`" for r,o,rr in rs)
  temporal(i,'entities')
  hq=[f for f in v if 'value' in out['facts'][f] and re.search('efficacy|primary_outcome|phase|adverse|safety|registry_status|comparator|uems',out['facts'][f]['predicate'])]
  if not hq:hq=[f for f in v if 'value' in out['facts'][f]][:5]
  highlight='\n'.join(brief_fact(q) for q in hq[:10]) or '- 此层没有可展示数值，需按研究及来源查看。'
  md(knowledge/f'intelligence/{i}.md',f"""# {x['canonical_name_zh']}：研究解读
返回 {l(i)}。
  
## 如何读这家机构
{background} {tech}
  
## 可验证的进展与边界
{highlight}
  
{bound} 候选值不作为事实投影。不同研究的样本或监管阶段不合并。
- 待核验入口：{ls(pn)}。
- 开放或已登记冲突：{conflict}。
  
## 下一步查证
优先核对对应登记与论文，逐项看人群、对照、终点、随访、辅助条件及安全事件。无公开来源时，只有授权工程可补查。
""")
  md(knowledge/f'snapshots/{i}.md',f"""# {x['canonical_name_zh']}：当前发布快照
返回 {l(i)}。权威生产基线 `{mnf['manifest_id']}`。这是新生成的发布摘要，不是历史快照，不包含病例历史。
  
{background} {tech}
  
- 关联研究：{ls(studies)}。
- 角色概览：{stat(dict(roles)) or '未同步'}。
- 已核实 Fact：{len(v)} 条；Pending：{len(pn)} 条；部分核实或隔离：{len(rest)} 条。
- 研究边界：{bound}
""")
  md(knowledge/relpath('entities',i),f"""# {x['canonical_name_zh']}
  
## 01 主体与命名
`{i}` · {x.get('canonical_name_en','')} · {x.get('country_region','')} · {x['entity_type']}。{'、'.join(x.get('aliases',[]))}。组织边界：{x.get('organization_scope','见研究关系')}。
  
## 02 研究定位
{background}
  
## 03 技术路线与作用边界
{tech} 主题：{scope}。以上为针对历史档案的安全改写，不作为 verified Fact。
  
## 04 管线与研究进展
{route or '暂无可发布研究。'}
  
## 05 临床设计、转化阶段与样本量
请核对各 Study 的阶段、对照、实际入组与终点口径。未投影不代表 0，不混用非 SCI 或临床前结果。
  
## 06 权威事实与待核验状态
{blocks(fs)}
  
## 07 关键来源定位
{ls(ev)}。不发布论文全文、患者相关证据或内部核验稿。
  
## 08 时间线
[事件时间线](../timelines/{i}.md) · [当前发布快照](../snapshots/{i}.md)。来源更新 {x.get('source_updated_at','未披露')}；最近核验 {x.get('last_verified_at','未披露')}。
  
## 09 冲突及阴性结果
{conflict}。跨研究的结局不可合并；阴性结果和不良事件见相应 Fact。
  
## 10 临床意义与证据边界
{bound} [研究解读](../intelligence/{i}.md)。
  
## 11 后续核验方向
待核验继续保留 Pending。查对应 Study 的终点、队列和角色是否有明确新增原始结果，不据本发布层判定患者适用或可及性。
  
## 12 研究归属
{roleline or '无可同步关系。'}。同一 Study 共享，角色不等于独立队列。
""")
  integrity[i]={'background':i in bkg,'study_count':len(studies),'linked_fact_count':len(fs),'linked_source_count':len(ev)}
 # Machine-searchable safe fields are explicit. Never join from the Store or index excluded IDs.
 search=[]
 for i,x in out['entities'].items():
  search.append(dict(id=i,kind='entity',title=x['canonical_name_zh'],title_en=x.get('canonical_name_en'),region=x.get('country_region'),topics=x.get('technology_tags',[]),path=relpath('entities',i)))
 for i,x in out['studies'].items():
  search.append(dict(id=i,kind='study',title=x['title'],external_ids=x.get('external_ids',[]),study_type=x['study_type'],status=x['identity_status'],phase=x.get('design',{}).get('phase'),related_study_ids=x.get('related_study_ids',[]),related_study_links=x.get('related_study_links',[]),path=relpath('studies',i)))
 jd(knowledge/'indexes/search.json',search)
 jd(knowledge/'indexes/fact_status.json',{status:sorted(i for i,f in out['facts'].items() if f['verification_status']==status) for status in sorted({f['verification_status'] for f in out['facts'].values()})})
 md(knowledge/'README.md',f"""# SCI Radar 知识发布层
  
只读安全投影；不等于权威 Store，不承载 K3 审批，不提供个体临床决策。输入：`{mnf['manifest_id']}`。
  
- [浏览全部公开投影](indexes/catalog.md) · [搜索索引](indexes/search.json) · [事实核验状态索引](indexes/fact_status.json)
- [发布清单](manifest.yaml)。受限内容可能未投影，不凭接近或相似的登记号推断个体关联。
- 后续更新：先完成 SCI Radar K3 审批和正式事务，重新生成候选差异，之后走独立复核与单独批准的 Git 流程。GitHub PR 审批不替代 K3。
- 权威 Store、原始资料和历史记录只在授权锁定生产包恢复。发布版关联指向同一投影内现有记录；不开放患者级索引。
""")
 cat=['# SCI Radar 可同步目录','','## 主体']+[f"- {l(i,title=x['canonical_name_zh'])} · {i}" for i,x in out['entities'].items()]+['','## 研究']+[f"- {l(i,title=x['title'])} · {i}" for i,x in out['studies'].items()]
 md(knowledge/'indexes/catalog.md','\n'.join(cat))
 hashes={f.relative_to(knowledge).as_posix():h(f.read_bytes()) for f in sorted(knowledge.rglob('*')) if f.is_file()}
 return hashes,integrity
def scan_release(root,out,deny,aliases):
 # Scan every generated byte (including reverse indexes and rendered Markdown) as a separate second pass.
 problems=[]
 private_ids=set(deny)
 assert 'cases' in out and not out['cases']
 allowed_urls=re.compile(r'https://[^\s\),<>"]+')
 linkrx=re.compile(r'(?<!!)\[[^\]\n]+\]\(([^)\s]+)\)')
 for f in sorted(root.rglob('*')):
  if not f.is_file():continue
  s=f.read_text();cl=clean(s).casefold()
  # Boundary-aware matches prevent accidental collisions between similarly numbered IDs.
  hits=[i for i in private_ids if re.search(r'(?<![\w.-])'+re.escape(i.casefold())+r'(?![\w.-])',cl)]
  if hits:problems.append((f.relative_to(root).as_posix(),'restricted identifier',len(hits)))
  if any(a in cl for a in aliases):problems.append((f.relative_to(root).as_posix(),'alias match'))
  for v in allowed_urls.findall(s):
   if url(v.rstrip('.'))!=v.rstrip('.'):problems.append((f.relative_to(root).as_posix(),'unapproved URL'))
  if re.search(r'(?i)\b(?:access_token|password|private_key|x-amz-signature|authorized_user)\b|[\w.-]+@[\w.-]+\.[a-z]{2,}|/workspace/|docs\.google\.com|drive\.google\.com|患者[ ]*\d+[ ]*岁',s):problems.append((f.relative_to(root).as_posix(),'sensitive shape'))
  for target in linkrx.findall(s) if f.suffix=='.md' else ():
   if target.startswith('https:'):continue
   link=(f.parent/target).resolve()
   if not link.is_file() or not link.is_relative_to(root.resolve()):problems.append((f.relative_to(root).as_posix(),'broken link',target))
 assert not problems,problems[:24]
 return {'result':'PASSED','checked_files':sum(p.is_file() for p in root.rglob('*')),'private_ids_quarantined':len(private_ids),'individual_alias_tests':len(aliases),'broken_links':0,'disallowed_source_paths':0}
def extract_input(zp,dest,expected):
 import zipfile,stat
 if h(zp.read_bytes())!=expected:raise ValueError('locked input SHA-256 mismatch')
 with zipfile.ZipFile(zp) as z:
  names=set()
  for x in z.infolist():
   p=Path(x.filename)
   if p.is_absolute() or '..' in p.parts or x.filename in names or stat.S_ISLNK(x.external_attr>>16) or '\\' in x.filename:raise ValueError('unsafe archive')
   names.add(x.filename)
   if x.filename.startswith('baseline/'):z.extract(x,dest)
def input_authority(base,manifest,digest):
 import sys
 sys.path.insert(0,str(base/'src'))
 from knowledge.store.manifest_manager import load_manifest,compute_store_digest
 from knowledge.validation.validate_k1 import validate_store
 m=load_manifest(str(base));actual=compute_store_digest(str(base/'store'))
 if m['manifest_id']!=manifest or m['store_environment']!='production' or m['store_digest']!=actual or digest!=actual:raise ValueError('production authority mismatch')
 a=validate_store(str(base),scope='full')
 assert a['status']=='PASSED' and len(a['checks'])==11 and all(x['passed'] for x in a['checks']),a
 return m,a,compute_store_digest
def main(args):
 global aliases_global
 import tempfile,zipfile
 pub=args.output.resolve(); log=args.review.resolve()
 if pub.exists() or pub==log or log.is_relative_to(pub):raise ValueError('output must be a new isolated path and must not contain review data')
 log.mkdir(parents=True,exist_ok=True)
 bkg={}
 for row in args.background.read_text().splitlines():
  if not row.strip():continue
  i,*q=row.split('\t');assert len(q)==3 and i not in bkg
  bkg[i]=q
 payload_sha=h(args.zip.read_bytes())
 with tempfile.TemporaryDirectory(prefix='g001-authority-',dir=log.parent) as tmp:
  root=Path(tmp);extract_input(args.zip,root,args.zip_sha)
  base=root/'baseline';mn,a,dig=input_authority(base,args.manifest,args.digest)
  db=read(base)
  doc=base/'snapshots/full_docs/SCI-ENT-02_onward_v2.1.txt'
  content=doc.read_text(encoding='utf-8') if doc.is_file() else ''
  study=db['studies'].get('STD-NCT04697472',{})
  up_anchor=all(term in content for term in ('NCT04697472','38769431','72%','90%','60 例完成者','先经历标准化纯康复训练期')) and '38769431' in [e['value'] for e in study.get('external_ids',[])]
  o,deny,aliases_global=decisions(db,up_anchor)
  table(log/'23_所有Fact值发布决策_私密.csv',['fact_id','verification_status','authority_support_statuses','decision','has_release_value','certainty','study_ref'],((i,d['verification_status'],';'.join(sorted({r['source_support_status'] for r in d['fact_evidences']})),o['facts'].get(i,{}).get('value_access',deny.get(i,'not_projected')),'value' in o['facts'].get(i,{}),o['facts'].get(i,{}).get('value_certainty',''),o['facts'].get(i,{}).get('publication_context',{}).get('study_ref','')) for i,d in db['facts'].items()))
  assert all(set(o[m])|{i for i in db[m] if i in deny}==set(db[m]) for m in KEY)
  path=pub/'knowledge';hsh,integrity=render(path,o,bkg,mn,payload_sha,h(Path(__file__).read_bytes()))
  restricted={m:len(db[m])-len(o[m]) for m in KEY}
  cover={m:dict(input=len(db[m]),projected=len(o[m]),excluded=restricted[m]) for m in KEY}
  future=sorted(set(o['entities'])-set(bkg))
  # Manifest is valid YAML (JSON subset). Self reference is intentionally avoided.
  release=dict(schema='sci-radar-release-1',authority='read_only_safe_projection',input_manifest=mn['manifest_id'],input_store_digest=mn['store_digest'],input_zip_sha256=payload_sha,projection_policy_sha256=h(Path(__file__).read_bytes()),fact_release_policy_sha256=h(Path(__file__).with_name("g11_policy.py").read_bytes()),safe_background_sha256=h(args.background.read_bytes()),coverage=cover,background_review_required_count=len(future),file_count=len(hsh)+1,file_hashes=hsh,file_hash_scope='knowledge relative paths excluding manifest.yaml itself; Git tree and private whitelist cover manifest',release_payload_sha256=h(json.dumps(hsh,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()),excluded_total=sum(restricted.values()),fact_values_released=sum('value' in f for f in o['facts'].values()),summary='K3 production unchanged; patient records, bearer links, licensed source bytes, and internal histories excluded; new curated view only')
  jd(path/'manifest.yaml',release)
  gate=scan_release(path,o,deny,aliases_global)
  assert dig(str(base/'store'))==mn['store_digest']
  jd(log/'02_生产11项审计.json',a)
  jd(log/'03_安全扫描与完整性.json',dict(scan=gate,coverage=cover,substantive_entity_dossiers=integrity,access_label='隔离初审，等待独立验收',store_digest_before=mn['store_digest'],store_digest_after=dig(str(base/'store')),new_entity_background_requires_review=future))
  actions=[]
  for m in KEY:
   for i,d in db[m].items():
    rule=deny.get(i);before=base/'store'/m/(i+'.yaml')
    status='C' if rule else 'B'
    tgt='' if rule else 'knowledge/'+relpath(m,i)
    actions.append((m,i,status,rule or '安全投影；见字段清单',tgt,'授权生产 ZIP: '+str(before.relative_to(root))))
  table(log/'04_全量对象分类_私密.csv',['model','authority_id','decision','reason','release_file','restricted_restore_location'],actions)
  table(log/'05_隔离对象与恢复_私密.csv',['model','authority_id','decision','reason','release_file','restricted_restore_location'],(row for row in actions if row[2]=='C'))
  def fldrows():
   for m in KEY:
    for i,d in db[m].items():
     pubrec=o[m].get(i) or {}
     for loc,v in walk(d):
      if not loc:continue
      policy='C' if i in deny else field(m,loc)
      p0=loc[0];name={'evidence_ids':'evidence_ids','fact_evidences':'evidence','locator':'section_tags','endpoints':'endpoints'}.get(p0,p0)
      if p0=='value' and 'value' not in pubrec:policy='C'
      if policy!='C' and (name not in pubrec and not (p0=='locator' and 'locator' in pubrec)):policy='C'
      if m=='studies' and p0 in ('population','design','status','sample_size') and len(loc)>1 and isinstance(loc[1],str):
       if pubrec.get(p0,{}).get(loc[1]) is None:policy='C'
      reason=deny.get(i) or ('stable_identifier' if policy=='A' else 'sanitized_allowlist_or_lossy_projection' if policy=='B' else 'not_exported_in_safe_projection')
      yield m,i,'.'.join(map(str,loc)),policy,reason
  table(log/'06_逐字段分类_私密.csv',['model','authority_id','field_path','decision','reason'],fldrows())
  with zipfile.ZipFile(args.zip) as z:
   rmap={r[5].split(': ',1)[1]:r for r in actions}
   def pr():
    for p in sorted(q for q in z.namelist() if not q.endswith('/')):
     if p in rmap: yield p,rmap[p][2],rmap[p][3],rmap[p][4];continue
     if re.match(r'baseline/(wiki/(?:entities|studies|timelines|intelligence)/|indexes/)',p):yield p,'B' if '/cases/' not in p and '/CASE-' not in p else 'C','仅按已准许的对象重新编译；不拷贝源字节','重建视图；无原样复制'
     else:yield p,'C','原始字节不进入发布树；仅授权 ZIP 恢复',''
   table(log/'07_全部输入文件处置_私密.csv',['input_file','classification','reason','release_mapping'],pr())
  table(log/'08_逐发布文件白名单.csv',['release_path','classification','sha256','bytes'],(('knowledge/'+f,'B',h((path/f).read_bytes()),(path/f).stat().st_size) for f in sorted([*hsh,'manifest.yaml'])))
  current={**hsh,'manifest.yaml':h((path/'manifest.yaml').read_bytes())}
  old={}
  if args.previous:
   prev=yaml.safe_load(args.previous.read_bytes());assert prev['schema']==release['schema']
   old={**prev['file_hashes'],'manifest.yaml':h(args.previous.read_bytes())}
  prevdeny={}
  if args.previous_exclusions:
   with args.previous_exclusions.open(encoding='utf-8-sig') as f:
    prevdeny={(x['model'],x['authority_id']):x['reason'] for x in csv.DictReader(f)}
  deny_now={(r[0],r[1]):r[3] for r in actions if r[2]=='C'}
  diff=dict(added=sorted(current.keys()-old.keys()),removed=sorted(old.keys()-current.keys()),changed=sorted(i for i in old.keys()&current.keys() if old[i]!=current[i]),unchanged=sorted(i for i in old.keys()&current.keys() if old[i]==current[i]),exclusions_added=sorted(deny_now.keys()-prevdeny.keys()),exclusions_removed=sorted(prevdeny.keys()-deny_now.keys()),exclusions_changed=sorted(k for k in prevdeny.keys()&deny_now.keys() if prevdeny[k]!=deny_now[k]),previous_exclusions_baseline_supplied=bool(args.previous_exclusions))
  jd(log/'09_增改删与排除差异_私密.json',diff)
  print(json.dumps(dict(release=release['release_payload_sha256'],coverage=cover,files=release['file_count'],fact_values=release['fact_values_released'],gate=gate,new_background_needs_review=len(future),audit='11/11'),ensure_ascii=False,indent=2))
if __name__=='__main__':
 p=argparse.ArgumentParser(description=__doc__)
 for n in ['zip','output','review','background']:p.add_argument('--'+n,type=Path,required=True)
 for n in ['zip-sha','manifest','digest']:p.add_argument('--'+n,required=True)
 for n in ['previous','previous-exclusions']:p.add_argument('--'+n,type=Path)
 main(p.parse_args())
