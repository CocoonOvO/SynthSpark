import net from 'node:net'

const HOSTS = ['127.0.0.1', '::1', 'localhost']

function canConnect(host, port, timeout = 600) {
  return new Promise((resolve) => {
    const socket = net.connect({ host, port })
    let settled = false
    const finish = (value) => {
      if (settled) return
      settled = true
      socket.destroy()
      resolve(value)
    }
    socket.setTimeout(timeout)
    socket.once('connect', () => finish(true))
    socket.once('timeout', () => finish(false))
    socket.once('error', () => finish(false))
  })
}

/** 端口是否已被占用（本地 IPv4 / IPv6 / localhost 任一可连上即算占用） */
export async function isPortInUse(port) {
  for (const host of HOSTS) {
    if (await canConnect(host, port)) return true
  }
  return false
}

/** 统一的端口占用提示：告诉用户为什么失败、以及怎么查占用进程 */
export function portInUseMessage(port, purpose = 'e2e 服务') {
  return [
    `FAIL  端口 ${port} 已被占用：${purpose} 需要独占该端口（strictPort）。`,
    `      先查占用并停掉残留进程后再重试：ss -ltnp | grep ':${port}'`,
  ].join('\n')
}
