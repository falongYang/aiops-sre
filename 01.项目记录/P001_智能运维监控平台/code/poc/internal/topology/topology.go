// Package topology 端口设计 12.1.2 拓扑路径收敛（Nebula nGQL 语义 → Go 有向图）。
// 收敛目标：从异常节点集合找"最可能源头"公共上游，剔除下游衍生告警。
// 边语义：a -> b 表示 a 被 b 调用/依赖，即 a 是 b 的上游（影响从 a 传播到 b）。
package topology

import (
	"sort"
	"sync"

	"postaiops/poc/internal/model"
)

// Graph CI 有向依赖图。
type Graph struct {
	mu    sync.RWMutex
	nodes map[string]bool
	out   map[string][]string // from(上游) -> to(下游)
	in    map[string][]string // to(下游) -> from(上游)
}

// New 创建空图。
func New() *Graph {
	return &Graph{nodes: map[string]bool{}, out: map[string][]string{}, in: map[string][]string{}}
}

// AddEdge 添加从 from 到 to 的依赖边。
func (g *Graph) AddEdge(e model.TopoEdge) {
	g.mu.Lock()
	defer g.mu.Unlock()
	g.nodes[e.From] = true
	g.nodes[e.To] = true
	g.out[e.From] = appendUnique(g.out[e.From], e.To)
	g.in[e.To] = appendUnique(g.in[e.To], e.From)
}

func appendUnique(s []string, v string) []string {
	for _, x := range s {
		if x == v {
			return s
		}
	}
	return append(s, v)
}

// HasPath 判断 a 是否可达 b（深度≤maxDepth，默认 5，端口 12.1.2）。
func (g *Graph) HasPath(a, b string, maxDepth int) bool {
	if maxDepth <= 0 {
		maxDepth = 5
	}
	g.mu.RLock()
	defer g.mu.RUnlock()
	seen := map[string]bool{}
	stack := []string{a}
	depth := map[string]int{a: 0}
	for len(stack) > 0 {
		cur := stack[0]
		stack = stack[1:]
		if cur == b {
			return true
		}
		if depth[cur] >= maxDepth {
			continue
		}
		for _, nx := range g.out[cur] {
			if !seen[nx] {
				seen[nx] = true
				depth[nx] = depth[cur] + 1
				stack = append(stack, nx)
			}
		}
	}
	return false
}

// CommonUpstream 端口 12.1.2 Step3：反向追溯共同上游。
// 返回按"下游异常节点数"降序的候选根因集（最可能源头排前）。
func (g *Graph) CommonUpstream(abnormal []string) []Candidate {
	g.mu.RLock()
	defer g.mu.RUnlock()
	abset := map[string]bool{}
	for _, c := range abnormal {
		abset[c] = true
	}
	score := map[string]int{}
	// 对每个异常节点，向上游 BFS，凡是能把多个异常节点串起来的上游加分
	for start := range abset {
		stack := g.in[start]
		seen := map[string]bool{}
		for len(stack) > 0 {
			cur := stack[0]
			stack = stack[1:]
			if seen[cur] {
				continue
			}
			seen[cur] = true
			if !abset[cur] { // 上游本身非异常 → 作为候选源头
				score[cur]++
			}
			stack = append(stack, g.in[cur]...)
		}
	}
	out := make([]Candidate, 0, len(score))
	for u, cnt := range score {
		out = append(out, Candidate{CIID: u, Downstream: cnt})
	}
	sort.Slice(out, func(i, j int) bool { return out[i].Downstream > out[j].Downstream })
	return out
}

// Candidate 候选根因（公共上游）。
type Candidate struct {
	CIID       string `json:"ci_id"`
	Downstream int    `json:"downstream_count"`
}

// DownstreamOf 返回 b 的全部上游链（用于传播链展示）。
func (g *Graph) UpstreamChain(b string, maxDepth int) []string {
	if maxDepth <= 0 {
		maxDepth = 5
	}
	g.mu.RLock()
	defer g.mu.RUnlock()
	var chain []string
	seen := map[string]bool{}
	stack := g.in[b]
	for len(stack) > 0 {
		cur := stack[0]
		stack = stack[1:]
		if seen[cur] {
			continue
		}
		seen[cur] = true
		chain = append(chain, cur)
		if len(chain) >= maxDepth*5 {
			break
		}
		stack = append(stack, g.in[cur]...)
	}
	return chain
}

// TopologyMap 返回 ci -> 下游列表（供 RCA 告警档案，设计 12.1.4 topology 字段）。
func (g *Graph) TopologyMap() map[string][]string {
	g.mu.RLock()
	defer g.mu.RUnlock()
	out := make(map[string][]string, len(g.out))
	for k, v := range g.out {
		cp := make([]string, len(v))
		copy(cp, v)
		out[k] = cp
	}
	return out
}

// Export 导出节点与依赖边（供前端拓扑可视化）。Rel 在合并时保留首条关系。
func (g *Graph) Export() (nodes []string, edges []model.TopoEdge) {
	g.mu.RLock()
	defer g.mu.RUnlock()
	for n := range g.nodes {
		nodes = append(nodes, n)
	}
	sort.Strings(nodes)
	for from, tos := range g.out {
		for _, to := range tos {
			edges = append(edges, model.TopoEdge{From: from, To: to, Rel: "DEPENDS_ON/CALLS"})
		}
	}
	sort.Slice(edges, func(i, j int) bool {
		if edges[i].From != edges[j].From {
			return edges[i].From < edges[j].From
		}
		return edges[i].To < edges[j].To
	})
	return nodes, edges
}

// SeedBizops 构建企业风格依赖拓扑（上游 -> 下游），供 POC 与验证程序复用。
func SeedBizops() *Graph {
	g := New()
	edges := []model.TopoEdge{
		{From: "D04-SYS1", To: "D01-SYS2", Rel: "DEPENDS_ON"}, // MySQL -> 统一身份认证
		{From: "D04-SYS2", To: "D01-SYS2", Rel: "DEPENDS_ON"}, // Redis -> 统一身份认证
		{From: "D01-SYS2", To: "D01-SYS1", Rel: "CALLS"},       // 认证 -> CRM
		{From: "D01-SYS2", To: "D01-SYS3", Rel: "CALLS"},       // 认证 -> 订单
		{From: "D01-SYS2", To: "D01-SYS4", Rel: "CALLS"},       // 认证 -> 客户
		{From: "D01-SYS1", To: "D01-SYS3", Rel: "CALLS"},       // CRM -> 订单
		{From: "D04-SYS3", To: "D01-SYS1", Rel: "DEPENDS_ON"},  // MQ -> CRM
		{From: "D03-SYS2", To: "D01-SYS2", Rel: "DEPENDS_ON"},  // 权限 -> 认证
		{From: "D05-SYS2", To: "D01-SYS1", Rel: "CALLS"},       // 微信网关 -> CRM
	}
	for _, e := range edges {
		g.AddEdge(e)
	}
	return g
}
