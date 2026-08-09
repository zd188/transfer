/**
 * 并发闸门。
 *
 * 原系统扫描目录时是无限制的递归 Promise.all —— 一个大项目会瞬间发出上千个请求，
 * 浏览器排队、上游被打爆，外面只能靠 10 分钟超时兜底。
 * 这里做一个全局唯一的信号量，所有目录请求共用，保证对上游的压力恒定。
 *
 * ⚠️ 不可重入，因此有一条硬性约定：**只在 api/docsys.ts 里获取槽位，别处一律不许再包一层**。
 * 违反会死锁 —— 外层任务占满全部槽位后各自去等内层的槽，没有任何一个能完成。
 * 上层要并发就直接 Promise.all，真正的限流在这一层已经做掉了。
 */
export class Pool {
  private active = 0
  private queue: (() => void)[] = []

  constructor(private readonly limit: number) {}

  async run<T>(fn: () => Promise<T>): Promise<T> {
    if (this.active >= this.limit) {
      await new Promise<void>((resolve) => this.queue.push(resolve))
    }
    this.active++
    try {
      return await fn()
    } finally {
      this.active--
      this.queue.shift()?.()
    }
  }

  get pending(): number {
    return this.active + this.queue.length
  }
}

/** 目录/文件请求统一走这里。6 是对远端 MxsDoc 比较友好的经验值。 */
export const netPool = new Pool(6)
