// Package gateway 模型网关（设计 WP-02 / 12.1.5）：根因推理"模型可插拔"。
// R2 大模型合规选型未决前，默认 Internal 规则推理（零外部依赖、可演示）；
// 交付总决策 ExternalLLM 后，仅需将 Reasoner 换成 ExternalLLMReasoner，RCA 流水线零改动。
package gateway

import (
	"bytes"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"sort"
	"strings"
	"time"

	"postaiops/poc/internal/model"
)

// Reasoner 根因推理器接口（阶段5 联合推理）。
type Reasoner interface {
	Name() string
	Analyze(b *model.ContextBundle) (*model.RCAResult, error)
}

// ===== Internal 规则推理（默认，满足 R5 不依赖大模型） =====

// InternalReasoner 基于拓扑+变更+日志+知识库的规则推理（端口 12.1.4 约束1/2/幻觉防护）。
type InternalReasoner struct{}

// NewInternal 创建。
func NewInternal() *InternalReasoner { return &InternalReasoner{} }

// Name 实现 Reasoner。
func (r *InternalReasoner) Name() string { return "internal" }

// Analyze 执行规则推理，输出 Top3 根因 + 证据链 + 处置建议。
func (r *InternalReasoner) Analyze(b *model.ContextBundle) (*model.RCAResult, error) {
	start := time.Now()
	res := &model.RCAResult{
		EventUUID: b.EventUUID,
		TS:        time.Now(),
		Reasoner:  "internal",
	}
	// 还原拓扑（bundle.Topology: ci -> 下游列表）
	abCI := map[string]bool{}
	for _, a := range b.AlertSummary {
		abCI[a.CIID] = true
	}
	// 候选根因：异常节点的公共上游（端口 12.1.2 收敛）
	cands := rankRoots(b)
	// 变更加权（端口 12.1.4 changes / 12.1.3 阶段4）
	changeByCI := map[string]model.ChangeEvent{}
	for _, c := range b.Changes {
		changeByCI[c.CIID] = c
	}
	logByCI := map[string][]model.LogEntry{}
	for _, l := range b.Logs {
		logByCI[l.CIID] = append(logByCI[l.CIID], l)
	}
	var roots []model.RootCandidate
	evIdx := 0
	ref := func() string { evIdx++; return fmt.Sprintf("E%d", evIdx) }
	for _, c := range cands {
		rc := model.RootCandidate{CICode: c}
		conf := 0.55
		var explParts []string
		if ch, ok := changeByCI[c]; ok {
			rc.RootType = "config_change"
			conf += 0.25
			rc.EvidenceRefs = append(rc.EvidenceRefs, ref())
			explParts = append(explParts, fmt.Sprintf("故障前存在[%s]变更(%s)：%s", ch.Type, ch.Time.Format("15:04"), ch.Detail))
		}
		if logs := logByCI[c]; len(logs) > 0 {
			conf += 0.1
			for i := 0; i < len(logs); i++ {
				rc.EvidenceRefs = append(rc.EvidenceRefs, ref())
			}
			explParts = append(explParts, fmt.Sprintf("日志出现[%s]%d条（如：%s）", logs[0].Level, len(logs), truncate(logs[0].Msg, 40)))
		}
		// 指标趋势证据
		if seg, ok := b.Metrics[c]; ok {
			conf += 0.05
			rc.EvidenceRefs = append(rc.EvidenceRefs, ref())
			explParts = append(explParts, fmt.Sprintf("指标(%s)趋势：%s", seg.Trend, seg.Trend))
		}
		// 上游命中异常节点加权（设计 12.1.2 公共上游）
		if upstreamOfAbnormal(c, b.Topology, abCI) {
			conf += 0.05
		}
		if rc.RootType == "" {
			rc.RootType = "dependency_failure"
		}
		if conf > 0.97 {
			conf = 0.97
		}
		rc.Confidence = round2(conf)
		rc.Explain = "【" + c + "】" + strings.Join(explParts, "；")
		roots = append(roots, rc)
	}
	// 若完全无候选（极端情况），退化为以首个异常节点为根
	if len(roots) == 0 && len(b.AlertSummary) > 0 {
		first := b.AlertSummary[0].CIID
		roots = append(roots, model.RootCandidate{
			CICode:     first,
			RootType:   "resource_exhaustion",
			Confidence: 0.6,
			Explain:    "无更上游节点，疑似本节点资源耗尽（推测）",
		})
	}
	// 按置信度排序取 Top3（变更/上游加权确保真正源头排前）
	sort.Slice(roots, func(i, j int) bool { return roots[i].Confidence > roots[j].Confidence })
	if len(roots) > 3 {
		roots = roots[:3]
	}
	res.TopCandidates = roots
	// 传播链：root -> ... -> 最下游异常节点
	res.PropagationChain = buildChain(b)
	// 处置建议
	res.Suggestions = suggestions(roots, changeByCI)
	// 知识匹配（阶段6 前置，端口 12.1.6 RAG）
	if len(b.KBCases) > 0 {
		sort.Slice(b.KBCases, func(i, j int) bool { return b.KBCases[i].Similarity > b.KBCases[j].Similarity })
		res.KBMatched = b.KBCases[0].CaseID
	}
	res.ElapsedMS = time.Since(start).Milliseconds()
	return res, nil
}

// rankRoots 还原拓扑并求公共上游（端口 12.1.2）。
func rankRoots(b *model.ContextBundle) []string {
	indeg := map[string]int{}
	outdeg := map[string]int{}
	nodes := map[string]bool{}
	for up, downs := range b.Topology {
		nodes[up] = true
		for _, d := range downs {
			nodes[d] = true
			indeg[d]++
			outdeg[up]++
		}
	}
	// 入度为 0 的节点更可能是源头
	type rs struct {
		ci  string
		sc  int
	}
	var list []rs
	for n := range nodes {
		list = append(list, rs{n, -indeg[n]})
	}
	sort.Slice(list, func(i, j int) bool { return list[i].sc > list[j].sc })
	out := make([]string, 0, len(list))
	for _, x := range list {
		out = append(out, x.ci)
	}
	return out
}

func buildChain(b *model.ContextBundle) []string {
	if len(b.AlertSummary) == 0 {
		return nil
	}
	// 取入度最低者为根，沿 Topology 向下游串联到告警节点
	roots := rankRoots(b)
	chain := []string{}
	visited := map[string]bool{}
	for _, r := range roots {
		if visited[r] {
			continue
		}
		// 仅串联仍含异常节点的路径
		walk(r, b.Topology, visited, &chain)
		if len(chain) > 0 {
			break
		}
	}
	if len(chain) == 0 {
		for _, a := range b.AlertSummary {
			chain = append(chain, a.CIID)
		}
	}
	return chain
}

func walk(cur string, topo map[string][]string, visited map[string]bool, chain *[]string) {
	if visited[cur] {
		return
	}
	visited[cur] = true
	*chain = append(*chain, cur)
	for _, nx := range topo[cur] {
		walk(nx, topo, visited, chain)
	}
}

// upstreamOfAbnormal 判断 c 是否为任一异常节点的（直接/间接）上游（设计 12.1.2 公共上游）。
func upstreamOfAbnormal(c string, topo map[string][]string, abCI map[string]bool) bool {
	stack := topo[c]
	seen := map[string]bool{}
	for len(stack) > 0 {
		cur := stack[0]
		stack = stack[1:]
		if abCI[cur] {
			return true
		}
		if seen[cur] {
			continue
		}
		seen[cur] = true
		stack = append(stack, topo[cur]...)
	}
	return false
}

func suggestions(roots []model.RootCandidate, ch map[string]model.ChangeEvent) []string {
	var s []string
	for _, r := range roots {
		switch r.RootType {
		case "config_change":
			if c, ok := ch[r.CICode]; ok {
				s = append(s, fmt.Sprintf("回滚%s变更(%s)", r.CICode, c.Type))
			}
			s = append(s, fmt.Sprintf("检查%s相关慢查询/锁等待", r.CICode))
		case "resource_exhaustion":
			s = append(s, fmt.Sprintf("扩容/清理%s资源（CPU/内存/连接）", r.CICode))
		case "dependency_failure":
			s = append(s, fmt.Sprintf("排查%s上游依赖健康度", r.CICode))
		default:
			s = append(s, fmt.Sprintf("人工核查%s", r.CICode))
		}
	}
	if len(s) == 0 {
		s = append(s, "收集变更/日志后人工确认根因")
	}
	return s
}

// ===== External LLM 推理（R2 决策落地：本地 Ollama / 云端 OpenAI 兼容 API） =====

// ExternalLLMReasoner 外部大模型推理（端口 12.1.4 Prompt 模板 + JSON 结构化输出）。
// 支持两类后端（见 LLMConfig.Provider）：ollama（本机本地模型）/ openai（云端或兼容 API）。
// 任意调用失败（网络不可达、超时、解析失败、返回空）均自动降级为 Internal 规则推理，
// 保证演示与生产不中断（设计 12.1.4 幻觉防护与可用性兜底的落地）。
type ExternalLLMReasoner struct {
	cfg      LLMConfig
	internal *InternalReasoner // 降级备用
}

// NewExternal 创建（参数来自 LLMConfig；enabled=false 由 NewReasoner 走 Internal）。
func NewExternal(cfg LLMConfig) *ExternalLLMReasoner {
	return &ExternalLLMReasoner{cfg: cfg, internal: NewInternal()}
}

// Name 实现 Reasoner。
func (r *ExternalLLMReasoner) Name() string { return "external-llm:" + r.cfg.Provider }

// Analyze 调用外部大模型做联合推理；失败则降级为 Internal 规则推理并标注 fallback。
func (r *ExternalLLMReasoner) Analyze(b *model.ContextBundle) (*model.RCAResult, error) {
	res, err := r.callLLM(b)
	if err != nil {
		fb, ferr := r.internal.Analyze(b)
		if ferr != nil {
			return nil, ferr
		}
		fb.Reasoner = "internal(fallback:" + r.cfg.Provider + ": " + firstLine(err.Error()) + ")"
		return fb, nil
	}
	return res, nil
}

// callLLM 构造 Prompt 并发起 HTTP 调用，解析结构化 JSON 为 RCAResult。
func (r *ExternalLLMReasoner) callLLM(b *model.ContextBundle) (*model.RCAResult, error) {
	start := time.Now()
	prompt := buildPrompt(b, r.cfg.SystemPrompt)

	var url string
	var body interface{}
	authHeader := ""
	switch r.cfg.Provider {
	case ProviderOllama:
		base := r.cfg.BaseURL
		if base == "" {
			base = "http://localhost:11434"
		}
		url = strings.TrimRight(base, "/") + "/api/chat"
		body = map[string]interface{}{
			"model":  r.cfg.Model,
			"stream": false,
			"format": "json", // Ollama 结构化输出
			"options": map[string]interface{}{
				"temperature": r.cfg.Temperature,
				"num_predict": r.cfg.MaxTokens,
			},
			"messages": []map[string]string{
				{"role": "system", "content": r.cfg.SystemPrompt},
				{"role": "user", "content": prompt},
			},
		}
	case ProviderOpenAI:
		base := r.cfg.BaseURL
		if base == "" {
			base = "https://api.openai.com/v1"
		}
		url = strings.TrimRight(base, "/") + "/chat/completions"
		body = map[string]interface{}{
			"model":          r.cfg.Model,
			"temperature":    r.cfg.Temperature,
			"max_tokens":     r.cfg.MaxTokens,
			"response_format": map[string]string{"type": "json_object"},
			"messages": []map[string]string{
				{"role": "system", "content": r.cfg.SystemPrompt},
				{"role": "user", "content": prompt},
			},
		}
		if r.cfg.APIKey != "" {
			authHeader = "Bearer " + r.cfg.APIKey
		}
	default:
		return nil, fmt.Errorf("unsupported LLM provider: %s", r.cfg.Provider)
	}

	jb, err := json.Marshal(body)
	if err != nil {
		return nil, err
	}
	req, err := http.NewRequest("POST", url, bytes.NewReader(jb))
	if err != nil {
		return nil, err
	}
	req.Header.Set("Content-Type", "application/json")
	if authHeader != "" {
		req.Header.Set("Authorization", authHeader)
	}

	client := &http.Client{Timeout: r.cfg.Timeout()}
	resp, err := client.Do(req)
	if err != nil {
		return nil, err
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return nil, fmt.Errorf("LLM HTTP %d", resp.StatusCode)
	}
	rb, err := io.ReadAll(resp.Body)
	if err != nil {
		return nil, err
	}
	content, err := extractContent(r.cfg.Provider, rb)
	if err != nil {
		return nil, err
	}
	out, err := parseLLMOut(content)
	if err != nil {
		return nil, err
	}
	if len(out.TopCandidates) == 0 {
		return nil, fmt.Errorf("LLM 返回空根因候选")
	}

	res := &model.RCAResult{
		EventUUID:       b.EventUUID,
		TS:              time.Now(),
		Reasoner:        "external-llm:" + r.cfg.Provider,
		PropagationChain: out.PropagationChain,
		Suggestions:     out.Suggestions,
	}
	for _, c := range out.TopCandidates {
		conf := c.Confidence
		if conf > 0.97 {
			conf = 0.97
		}
		res.TopCandidates = append(res.TopCandidates, model.RootCandidate{
			CICode:     c.CICode,
			RootType:   c.RootType,
			Confidence: round2(conf),
			Explain:    c.Explain,
		})
	}
	sort.Slice(res.TopCandidates, func(i, j int) bool {
		return res.TopCandidates[i].Confidence > res.TopCandidates[j].Confidence
	})
	if len(res.TopCandidates) > 3 {
		res.TopCandidates = res.TopCandidates[:3]
	}
	res.ElapsedMS = time.Since(start).Milliseconds()
	return res, nil
}

// llmOut LLM 结构化输出（对应设计 12.1.4 JSON Schema）。
type llmOut struct {
	TopCandidates []struct {
		CICode     string  `json:"ci_code"`
		RootType   string  `json:"root_type"`
		Confidence float64 `json:"confidence"`
		Explain    string  `json:"explain"`
	} `json:"top_candidates"`
	PropagationChain []string `json:"propagation_chain"`
	Suggestions      []string `json:"suggestions"`
}

// extractContent 从 Ollama / OpenAI 两种响应结构中抽取文本 content。
func extractContent(provider string, body []byte) (string, error) {
	var m map[string]interface{}
	if err := json.Unmarshal(body, &m); err != nil {
		return "", err
	}
	if provider == ProviderOllama {
		if msg, ok := m["message"].(map[string]interface{}); ok {
			if c, ok := msg["content"].(string); ok {
				return c, nil
			}
		}
	} else {
		if ch, ok := m["choices"].([]interface{}); ok && len(ch) > 0 {
			if c0, ok := ch[0].(map[string]interface{}); ok {
				if msg, ok := c0["message"].(map[string]interface{}); ok {
					if c, ok := msg["content"].(string); ok {
						return c, nil
					}
				}
			}
		}
	}
	return "", fmt.Errorf("无法从 LLM 响应中抽取 content")
}

// parseLLMOut 解析 LLM 输出的 JSON（兼容 ```json 代码围栏包裹）。
func parseLLMOut(s string) (*llmOut, error) {
	s = strings.TrimSpace(s)
	if strings.HasPrefix(s, "```") {
		if i := strings.Index(s, "{"); i >= 0 {
			if j := strings.LastIndex(s, "}"); j >= i {
				s = s[i : j+1]
			}
		}
	}
	var out llmOut
	if err := json.Unmarshal([]byte(s), &out); err != nil {
		return nil, err
	}
	return &out, nil
}

// buildPrompt 依据告警档案构造中文 Prompt（含结构化输出约束）。
func buildPrompt(b *model.ContextBundle, sys string) string {
	var sb strings.Builder
	sb.WriteString("请基于以下告警档案进行根因分析，并严格按末尾 JSON 结构输出。\n\n")
	sb.WriteString("【事件】" + b.EventUUID + "\n")
	sb.WriteString("【告警摘要】\n")
	for _, a := range b.AlertSummary {
		sb.WriteString(fmt.Sprintf("  - %s 指标=%s 值=%.1f 时间=%s\n", a.CIID, a.Metric, a.Value, a.Time))
	}
	sb.WriteString("【拓扑依赖（上游 -> 下游）】\n")
	for up, downs := range b.Topology {
		sb.WriteString(fmt.Sprintf("  %s -> %v\n", up, downs))
	}
	if len(b.Changes) > 0 {
		sb.WriteString("【变更】\n")
		for _, c := range b.Changes {
			sb.WriteString(fmt.Sprintf("  - %s %s %s: %s\n", c.CIID, c.Type, c.Time.Format("15:04"), c.Detail))
		}
	}
	if len(b.Logs) > 0 {
		sb.WriteString("【日志】\n")
		for _, l := range b.Logs {
			sb.WriteString(fmt.Sprintf("  - %s %s %s: %s\n", l.CIID, l.Level, l.TS.Format("15:04"), l.Msg))
		}
	}
	if len(b.Metrics) > 0 {
		sb.WriteString("【指标趋势】\n")
		for ci, m := range b.Metrics {
			sb.WriteString(fmt.Sprintf("  %s: %s\n", ci, m.Trend))
		}
	}
	if len(b.KBCases) > 0 {
		sb.WriteString("【知识库】\n")
		for _, k := range b.KBCases {
			sb.WriteString(fmt.Sprintf("  %s [%s] %s\n", k.CaseID, k.RootType, k.Summary))
		}
	}
	sb.WriteString("\n请输出 JSON：\n")
	sb.WriteString(`{
  "top_candidates":[{"ci_code":"<最可能根因CI>","root_type":"config_change|resource_exhaustion|dependency_failure|unknown","confidence":0.0,"explain":"<依据档案的事实说明>"}, ...最多3个],
  "propagation_chain":["<根因CI>","<下游受影响CI>", ...],
  "suggestions":["<处置建议1>","<处置建议2>"]
}`)
	return sb.String()
}

func firstLine(s string) string {
	if i := strings.IndexByte(s, '\n'); i >= 0 {
		return s[:i]
	}
	return s
}

func round2(x float64) float64 { return float64(int(x*100+0.5)) / 100 }
func truncate(s string, n int) string {
	if len(s) <= n {
		return s
	}
	return s[:n] + "..."
}
