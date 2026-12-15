"""G001.1 F02/F03: value gate and bounded context, derived from locked production only."""
import re
from urllib.parse import urlsplit
TYPES={'original_registry','original_paper','regulatory_file'}
AFFIRMATIVE={'直接支持','部分支持'}
UP={'any_improvement_rate':'有至少一项具临床意义的改善；力量或功能。','dual_responder_rate':'达到预设力量与灵活性双重应答。','uems_change':'ISNCSCI 上肢运动评分平均较基线变化。','grassp_s_change':'GRASSP 力量分量平均较基线变化。','grassp_p_change':'GRASSP 抓握表现分量平均较基线变化。','pinch_force_change':'捏力平均较基线变化。','tss_change':'总感觉评分平均较基线变化。'}
NEO={'enrolled_count':'入组','treated_count':'接受植入治疗','completed_followup_count':'完成主要终点随访','efficacy_analysis_count':'有效性分析集','safety_analysis_count':'安全性分析集'}
SETS={
 'planned_enrollment':'计划入组，不是实际人数','enrolled_count':'已入组，不等于治疗或分析集',
 'treated_count':'接受干预者','completed_followup_count':'完成对应随访者',
 'completed_12_month_count':'完成12个月随访者','efficacy_analysis_count':'疗效分析集','efficacy_analysis':'疗效分析集',
 'safety_analysis_count':'安全性分析集','safety_analysis':'安全性分析集','planned_protocol':'注册方案；不是实际结果',
 'screened_count':'筛查人群，不等于入组','randomized_count':'随机分组人群','primary_endpoint_analysis_count':'主要终点分析集',
 'paper_cohort_count':'论文所报队列','publication_participant_count':'对应论文的报告人数',
}
def support_gate(f,projected_evidence):
    # Evidence type and accessibility do not convert a Pending / existence-only link into value support.
    return [x for x in f.get('evidence',[]) if x.get('source_support_status') in AFFIRMATIVE and projected_evidence[x['evidence_id']]['source_type'] in TYPES]
def source_merge(id,e):
    v=e.get('source_url','')
    if v=='https://clinicaltrials.gov/study/NCT07840196' and e.get('source_date')=='2026-10-23' and e['source_type']=='original_registry':
        return dict(group_id='REG-NCT07840196-2026-10-23',kind='same_registry_version',registered_study='STD-NCT07840196',registry_version='2026-10-23',counting_scope='不把同一登记版本的多个证据 ID 计为独立来源或队列')
    if id=='EVID-M002-NOVAGO-SPROUT':
        return dict(group_id='SPONSOR-SPROUT2-PHASE',kind='sponsor_statement_same_trial',registered_study='STD-NCT07840196',counting_scope='申办方细分说明，与注册同属一个试验，不是独立临床样本')
    if v.rstrip('/')=='https://pmc.ncbi.nlm.nih.gov/articles/PMC11108781':
        return dict(group_id='PUB-PMID38769431',kind='same_publication',registered_study='STD-NCT04697472',counting_scope='同一论文的不同定位不计作独立复现')
    if v.rstrip('/')=='https://pubmed.ncbi.nlm.nih.gov/39706632':
        return dict(group_id='PUB-PMID39706632',kind='same_publication',registered_study='STD-NCT03935321',counting_scope='同一篇主要结果论文')
    # The known Keio publication and registration sources have distinct documents; repeated studies are not new cohorts.
    if id in ('EVID-B04-K-PAPER','EVID-B04-K-JRCT','EVID-B04-K-UMIN','EVID-B04-K-FOLLOW'):
        labels={'EVID-B04-K-PAPER':'PUB-PMID42481854','EVID-B04-K-JRCT':'REG-JRCTA031190228-V20','EVID-B04-K-UMIN':'REG-UMIN000035074','EVID-B04-K-FOLLOW':'FOLLOW-UMIN000050104'}
        return dict(group_id=labels[id],kind='same_cohort_distinct_source',registered_study='STD-JRCTA031190228',counting_scope='原始干预与后续观察承接同一队列；不能视为独立临床复现')
    return None

def context(f,raw,aff,public,up_anchor):
    i=f['fact_id'];who=f['subject_ref']; k=f['predicate']; source=raw.get('context') or {}
    if not isinstance(source,dict):source={}
    scope=SETS.get(source.get('analysis_set'),SETS.get(k,'原始库未明确分析集或不适用'))
    measure=SETS.get(k,'权威库未提供可安全发布的具体测量条件')
    row=source.get('timepoint')
    set_note=[]
    if not isinstance(row,str) or not re.fullmatch(r'(?:\d{4}-\d{2}-\d{2}|\d{4}|\d{1,3}(?:周|月|天)|\d{1,3}_?(?:months?|weeks?|days?))',row,re.I):
        row=None
    out={'authoritative_subject':who,'analysis_set':scope,'timepoint':row or '权威库未明确或不适用',
         'measurement_conditions':measure,
         'limits':['仅限本试验、分析集及已列支持范围；不是机构全部项目或同类产品的疗效。' if who.startswith('STD-') else '主体归属不表示所有项目的普遍结果；未明确研究归属时不得外推。'],
         'value_support_sources':[]}
    if who.startswith('STD-'):out['study_ref']=who
    if who.startswith('SCI-ENT') and k in UP and i.startswith('FACT-K21-ONW-'):
        assert up_anchor,'Missing approved Up-LIFT source context; numeric release must stop rather than infer it.'
        out.update(study_ref='STD-NCT04697472',analysis_set='Up-LIFT/ARC-EX 论文疗效队列；原始档案记录 65 入组、60 完成',
                   timepoint='论文的干预阶段结局；来源于 2024 年论文，不是 2024 年某日的测量',
                   measurement_conditions=UP[k]+' 治疗师监督；先标准化康复，后叠加经皮刺激，以自身阶段作比较。',
                   limits=['不比较同期随机对照；只描述所报告队列与试验流程。','不把旧语义键中的内部标签当分母；不外推至所有 SCI 人群、ARC-IM、ARC-BCI 或 LIFT Home。'])
        if k=='any_improvement_rate':out['limits'].append('90% 对应至少一项达到临床意义阈值；此 Fact 未明列分母，不据 90% 反推人数。')
        else:out['denominator']=60
    elif i.startswith('FACT-NEO-CONF-') and k in NEO:
        out.update(analysis_set=NEO[k],timepoint='研究层级；公告未逐项给出时间点',measurement_conditions='监管审评公告的对应人数口径；不是疗效终点数值',
                   limits=['仅限审评公告在原 Fact 标记为部分支持的人数口径；论文全文或独立一致性待核验。','不可进入 verified 样本量、确定性疗效或独立统计汇总。'])
    elif who=='STD-NCT03935321':
        if k=='efficacy_outcome':out.update(analysis_set='全文分析集 FAS',denominator=126,timepoint='6个月',measurement_conditions='主要结局：NG101 对安慰剂，上肢运动评分 UEMS 基线变化的组间比较；置信区间跨 0。')
        elif k=='enrolled_count':out.update(analysis_set='随机分组人群；原 Fact 的 enrolled_count 在该论文被支持为随机人数',measurement_conditions='NG101 80、安慰剂 49；不等于疗效分析集。')
        elif k=='efficacy_analysis_count':out.update(analysis_set='全文分析集 FAS',measurement_conditions='NG101 78、安慰剂 48；不与 129 名随机人群混用。')
        elif k=='safety_severe_ae_event_count':out.update(analysis_set='论文安全性报告',measurement_conditions='重度不良事件数；NG101 18 件、安慰剂 7 件；不是人数或 SAE 数。')
        out['limits']=['NISCI 随机对照试验：主要终点未见显著差异；其他分析不能取代主要结局。','重度与严重事件不混计；无信息时不填补。']
    elif who=='STD-NCT05054803':
        if k=='between_group_efficacy':out.update(analysis_set='完整病例疗效分析集',denominator=17,measurement_conditions='慢性创伤性不完全颈髓损伤；干预与安慰剂组比较，未见显著组间差异。')
        elif k=='adverse_event_total':out.update(analysis_set='18 人安全性分析集',denominator=18,measurement_conditions='安慰剂 26 件、活性组 54 件；共 4 件重度涉及 3 人，研究者均判为与治疗无关。',limits=['重度不等于严重（SAE）；80 是事件次数，不是人数或治疗相关 AE。'])
        elif k=='efficacy_analysis_count':out.update(analysis_set='完整病例疗效分析集',measurement_conditions='安慰剂 9、干预 8。')
        elif k=='randomized_count':out.update(analysis_set='随机分组人群',measurement_conditions='干预与安慰剂各 9 人。')
        elif k=='completed_followup_count':out.update(timepoint='12个月',analysis_set='完成对应随访者')
        elif k=='primary_endpoint_1_registered':out.update(timepoint='12个月',measurement_conditions='登记主要终点是发生不良事件；方案指标不是实际结果。')
    elif who=='STD-JRCTA031190228':
        if k in {'all_adverse_events_52wk','serious_adverse_events_52wk','graft_attributed_adverse_events_52wk','completed_followup_count','safety_analysis_count','isncsci_motor_change_median_52wk','primary_endpoint_1_registered'}:
            out.update(timepoint='52周',denominator=4,analysis_set='早期单臂报告同一治疗队列；4 人接受治疗并完成52周；功能为探索性')
        if k=='all_adverse_events_52wk':out['measurement_conditions']='论文表 2 全部记录的事件次数；同一人可发生多次。'
        if k=='serious_adverse_events_52wk':out['measurement_conditions']='论文表 2 按定义计入 SAE；研究者认为可能与采样有关。限制个体医学细节。'
        if k=='graft_attributed_adverse_events_52wk':out['measurement_conditions']='论文表 2 研究者归因；无移植物归因事件不是没有事件或没有风险。'
        if k=='isncsci_motor_change_median_52wk':out['measurement_conditions']='ISNCSCI 运动总分较基线变化的中位数；不发布可能描述极少数个体的范围。'
        if k=='possibly_research_related_adverse_events_registry':out.update(analysis_set='官方登记：同一队列中可能与研究相关的事件子集',denominator=4,timepoint='登记第20版结果',measurement_conditions='24 件均非严重；该计数不是论文全部 84 件的替代。')
        if k in ('planned_enrollment','enrolled_count','treated_count','screened_count'):out['measurement_conditions']=SETS[k]
        out['limits']=['只有早期小样本、开放单臂，无同期随机对照。','病例轨迹不发布；不能判断慢性 SCI 疗效或排除罕见风险。']
    elif who=='STD-NCT07840196' and k=='clinical_stage':
        out.update(analysis_set='不适用（试验阶段标签）',timepoint='登记版本日 2026-10-23；申办方公开页日期未核实',registry_version='2026-10-23',
                   measurement_conditions='注册 Phase 1；申办方使用 Phase 1b。两个来源在同一研究下，不代表实际临床转期。')
    elif k=='primary_endpoint_1_registered':
        out['analysis_set']='注册方案，不是已观察结果'
        if f.get('scheduled_window'):out['timepoint']=f['scheduled_window']
        out['measurement_conditions']='登记终点安全分类；如无具体条件，仅保留来源定位。'
    elif k.startswith('registry_'):
        out['analysis_set']='登记级字段，不是分析集'
        out['measurement_conditions']='依谓词区分登记状态、开始、完成或结果公布；不能互代为论文发表日期。'
    elif k.endswith('_52wk'):
        out['timepoint']='52周'
    for link in aff:
        eid=link['evidence_id']; e=public[eid]
        s=dict(evidence_id=eid,source_support_status=link['source_support_status'],
               source_type=e['source_type'],source_access_status=e.get('access_status','未记录'),
               raw_availability=e.get('raw_availability','未记录'))
        if e.get('source_merge'):s['source_group']=e['source_merge']['group_id']
        if k in UP and i.startswith('FACT-K21-ONW-'):s['locator']='PMC11108781：表2及正文'
        out['value_support_sources'].append(s)
    if not row and out['timepoint']=='权威库未明确或不适用' and f.get('effective_at'):
        out['source_effective_date']=f['effective_at']
    return out

def apply_value_gate(f,raw,public,up_anchor):
    if 'value' not in f:return None
    aff=support_gate(f,public)
    certainty=f['verification_status']; k=f['predicate']; i=f['fact_id']
    if not aff or certainty not in ('verified','partially_verified') or f['value_state'] in ('Pending',):
        f.pop('value')
        f['value_access']='withheld_no_affirmative_value_support'
        return 'withheld_no_affirmative_value_support'
    if certainty=='partially_verified':
        if not (i.startswith('FACT-NEO-CONF-') and k in NEO and f['subject_ref']=='STD-NCT06990412' and
                all(x['evidence_id']=='EVID-K1-NMPA-NEO' and x['source_support_status']=='部分支持' for x in aff)):
            f.pop('value');f['value_access']='withheld_partial_scope_not_sufficient'
            return 'withheld_partial_scope_not_sufficient'
        expected={'enrolled_count':'入组','treated_count':'植入','completed_followup_count':'随访','efficacy_analysis_count':'有效性分析集','safety_analysis_count':'安全性分析集'}
        if not any(expected[k] in str(v.get('support_note','')) and str(f['value']) in str(v.get('support_note','')) for v in raw['fact_evidences'] if v['evidence_id']=='EVID-K1-NMPA-NEO'):
            f.pop('value');f['value_access']='withheld_partial_scope_not_sufficient'
            return 'withheld_partial_scope_not_sufficient'
        f['value_certainty']='source_limited_not_confirmed'
        f['value_access']='published_limited_support_not_for_verified_projection'
    else:
        if not any(a['source_support_status']=='直接支持' for a in aff):
            f.pop('value');f['value_access']='withheld_no_direct_support_for_verified_projection'
            return 'withheld_no_direct_support_for_verified_projection'
        f['value_certainty']='supported_within_scope'
    f['publication_context']=context(f,raw,aff,public,up_anchor)
    return f['value_access']
