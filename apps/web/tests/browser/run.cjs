// Launched by manage.py verify-browser with a dedicated loopback fixture.
const path = require('node:path')
const { spawn } = require('node:child_process')

function runSuite(name, origin) {
  return new Promise((resolve, reject) => {
    const child = spawn(process.execPath, [path.join(__dirname, name + '.cjs')], {
      stdio: 'inherit',
      env: { ...process.env, FRONTEND_URL: origin },
      timeout: 180000
    })
    child.once('error', reject)
    child.once('exit', (code, signal) => {
      if (code === 0) resolve()
      else reject(new Error(name + ' exited with ' + (signal || code)))
    })
  })
}

async function main() {
  const outDir = process.argv[2]
  if (
    !outDir ||
    !process.env.SMARTLOCK_BROWSER_FIXTURE_PORT ||
    process.env.ISOLATED_BACKEND_FIXTURE !== '1'
  )
    throw new Error('Run python manage.py verify-browser from the repository root')
  const { build, preview } = await import('vite')
  const config = {
    build: { outDir, emptyOutDir: false },
    define: { 'import.meta.env.VITE_API_BASE': '""' }
  }
  await build(config)
  const server = await preview({
    ...config,
    preview: { host: '127.0.0.1', port: 0, strictPort: true }
  })
  const failures = []
  try {
    const origin = 'http://127.0.0.1:' + server.httpServer.address().port
    for (const name of [
      'acceptance',
      'material',
      'webkit',
      'device-console',
      'lock-simulator',
      'integration'
    ]) {
      console.log('Running browser suite:', name)
      try {
        await runSuite(name, origin)
      } catch (error) {
        console.error(error)
        failures.push(name)
      }
    }
  } finally {
    await server.close()
  }
  if (failures.length) throw new Error('Failed browser suites: ' + failures.join(', '))
}

main().catch((error) => {
  console.error(error)
  process.exitCode = 1
})
