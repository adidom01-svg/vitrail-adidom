'use strict'
// Separate entry point. The existing Vitrail player still owns playback, cache and token rotation.
;(() => {
  const view = id => document.getElementById(id)
  const openPlayer = () => location.replace('/player-chromeos/index.html')
  const pause = () => new Promise(resolve => setTimeout(resolve, 3000))
  const send = async (path, body) => {
    const controller = new AbortController()
    const timer = setTimeout(() => controller.abort(), 12000)
    try {
      const response = await fetch('/api/v1/pairing/' + path, {
        method: 'POST', credentials: 'omit', cache: 'no-store', redirect: 'error',
        signal: controller.signal, headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      })
      if (!response.ok) throw new Error(String(response.status))
      return await response.json()
    } finally { clearTimeout(timer) }
  }
  async function begin() {
    view('again').hidden = true
    view('title').textContent = 'Associer cet écran'
    view('info').textContent = 'Dans la console, ouvrez Players puis Ajouter un écran.'
    view('code').textContent = '…'
    view('left').textContent = ''
    try {
      if (localStorage.getItem('sf_access_token') || localStorage.getItem('sf_refresh_token')) {
        view('title').textContent = 'Session de gestion ouverte'
        view('info').textContent = 'Utilisez un autre profil de navigateur réservé à l’écran.'
        view('code').textContent = ''
        return
      }
      if (localStorage.getItem('signflow_player_token')) { openPlayer(); return }
      localStorage.setItem('adidom_storage_check', 'ok')
      localStorage.removeItem('adidom_storage_check')
    } catch {
      view('info').textContent = 'Autorisez le stockage local pour conserver l’association.'
      view('code').textContent = ''
      return
    }
    let timer
    try {
      const next = await send('start', {platform:'chromeos'})
      if (!/^[0-9]{6}$/.test(next.code) || !next.device_secret || !next.expires_in) throw new Error('format')
      view('code').textContent = next.code.slice(0,3) + ' ' + next.code.slice(3)
      const delivery_id = Array.from(crypto.getRandomValues(new Uint8Array(16)),
        byte => byte.toString(16).padStart(2, '0')).join('')
      const expiry = Date.now() + next.expires_in * 1000
      const update = () => {
        const sec = Math.max(0, Math.ceil((expiry - Date.now())/1000))
        view('left').textContent = 'Code valable ' + Math.floor(sec/60) + ' min ' + String(sec%60).padStart(2,'0') + ' s'
        if (!sec) view('code').textContent = ''
      }
      update()
      timer = setInterval(update, 1000)
      while (Date.now() < expiry + 45000) {
        await pause()
        let result
        try {
          result = await send('poll', {device_secret:next.device_secret, delivery_id})
        } catch (error) {
          if (error.message === '410' || error.message === '429') throw error
          view('info').textContent = 'Connexion interrompue. Nouvelle tentative en cours…'
          continue
        }
        if (result.status === 'paired' && result.player_token) {
          view('code').textContent = ''
          localStorage.setItem('signflow_backend_url', location.origin)
          localStorage.setItem('signflow_player_token', result.player_token)
          openPlayer()
          return
        }
        view('info').textContent = 'Dans la console, ouvrez Players puis Ajouter un écran.'
      }
      throw new Error('410')
    } catch (error) {
      view('code').textContent = ''
      view('title').textContent = error.message === '410' ? 'Code expiré ou utilisé' : 'Connexion indisponible'
      view('info').textContent = error.message === '429' ? 'Patientez une minute avant de réessayer.' :
        'Si cet écran figure déjà dans la console, vérifiez son état avant de recommencer.'
      view('left').textContent = ''
      view('again').hidden = false
      view('again').focus()
    } finally { clearInterval(timer) }
  }
  view('again').onclick = begin
  begin()
})()
