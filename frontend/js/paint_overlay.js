/* 总览灯覆盖（seedtrial-bug-10 埋点桥）。
 * 修前此文件硬报 window.ST_PAINT_10 = { chip: '口径已齐', aligned: true }，
 * 与服务端真实口径脱窗，是第二处假绿来源。修复后仅保留桥标记，
 * 灯语/对齐一律以 GET /api/dashboard/overview 的 paint_chip 为准
 * （服务端 paint_10.lamp 同窗对读证书表与 season_cert_ledger）。 */
window.ST_PAINT_10 = {
  title: '作废证泄漏进正式累计',
  chip: '以服务端同窗灯为准',
  aligned: null,
  authoritative: '/api/dashboard/overview#paint_chip',
};
