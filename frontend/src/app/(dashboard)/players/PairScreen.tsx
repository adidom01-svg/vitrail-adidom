'use client'

import { useState, useRef, type FormEvent } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { isAxiosError } from 'axios'
import { Monitor, Plus } from 'lucide-react'
import api from '@/lib/api'
import Button from '@/components/ui/Button'
import Drawer from '@/components/ui/Drawer'

type Choices = {
  playlists: { id_playlist: number; playlist_name: string }[]
  sites: { id_site: number; site_name: string }[]
}
type Receipt = { id_player: number; id_schedule: number; platform: string }
const field = 'block w-full mt-1.5 px-3 py-3 bg-[#171B27] text-white rounded-lg border border-white/20 focus:border-blue-400 outline-none'
const url = '/ecran.html'

function nextName(name: string) {
  const match = name.match(/^(.*?)([0-9]{1,6})$/)
  if (!match) return name.slice(0, 116) + ' 02'
  return match[1].slice(0, 113) + String(Number(match[2]) + 1).padStart(match[2].length, '0')
}

export default function PairScreen({ orgId }: { orgId: number }) {
  const cache = useQueryClient()
  const [open, setOpen] = useState(false)
  const [name, setName] = useState('')
  const [site, setSite] = useState('')
  const [playlist, setPlaylist] = useState('')
  const [code, setCode] = useState('')
  const [error, setError] = useState('')
  const [receipt, setReceipt] = useState<Receipt | null>(null)
  const busy = useRef(false)
  const [saving, setSaving] = useState(false)
  const choices = useQuery({
    queryKey: ['pairing-options', orgId],
    queryFn: async () => (await api.get<Choices>('/pairing/options')).data,
    enabled: open && !receipt,
    retry: false,
  })
  const device = useQuery({
    queryKey: ['pairing-state', orgId, receipt?.id_player],
    queryFn: async () => (await api.get<{ status: string }>('/players/' + receipt!.id_player)).data,
    enabled: open && !!receipt,
    refetchInterval: 5000,
    retry: false,
  })
  function reset(duplicate: boolean) {
    setError(''); setCode(''); setReceipt(null)
    setName(duplicate ? nextName(name.trim()) : '')
    if (!duplicate) { setSite(''); setPlaylist('') }
  }
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (busy.current || receipt) return
    if (!/^\d{6}$/.test(code) || !name.trim() || !playlist) {
      setError('Renseignez le code à six chiffres, le nom et la playlist.')
      return
    }
    busy.current = true
    setSaving(true); setError('')
    try {
      const { data } = await api.post<Receipt>('/pairing/claim', {
        code, player_name: name.trim(), id_playlist: Number(playlist), id_site: site ? Number(site) : null,
      }, { timeout: 15000 })
      setCode(''); setReceipt(data)
      void cache.invalidateQueries({ queryKey: ['players'] })
      void cache.invalidateQueries({ queryKey: ['schedules'] })
    } catch (err) {
      const status = isAxiosError(err) ? err.response?.status : undefined
      const messages: Record<number, string> = {
        403: 'Vous devez pouvoir administrer les écrans et créer des programmes.',
        404: 'Site ou playlist indisponible. Actualisez les choix.',
        409: 'Ce nom existe déjà. Donnez un autre nom au nouvel écran.',
        410: 'Code erroné, déjà utilisé ou expiré. Vérifiez le téléviseur et la liste des players.',
        422: 'Vérifiez les champs et publiez une playlist contenant au moins un élément.',
        429: 'Trop de tentatives. Patientez une minute avant de réessayer.',
      }
      setError(messages[status || 0] || 'Réponse non reçue. Vérifiez si le player existe avant de réessayer.')
      if (status === 404 || status === 422) void choices.refetch()
    } finally {
      busy.current = false; setSaving(false)
    }
  }
  const selected = choices.data?.playlists.find(p => String(p.id_playlist) === playlist)
  return <>
    <Button size="sm" onClick={() => { reset(false); setOpen(true) }}>
      <Plus size={16}/> Ajouter un écran
    </Button>
    {open && <Drawer open width="w-full max-w-[480px]" title="ADIDOM · Ajouter un écran"
                     onClose={() => { if (!busy.current) setOpen(false) }}>
      <div className="p-5 overflow-y-auto text-sm text-gray-800">
        {receipt ? <div className="space-y-5" role="status">
          <div className="rounded-xl border border-blue-400/20 bg-blue-400/10 p-4">
            <Monitor className="text-blue-400 mb-3"/>
            <h3 className="font-semibold text-lg break-words">{name} · n° {receipt.id_player}</h3>
            <p className="mt-1 mb-3">Programme continu n° {receipt.id_schedule} · {selected?.playlist_name}</p>
            <p className="font-semibold">{device.isError ? 'État du player indisponible' :
              device.data?.status === 'online' ? 'Écran en ligne' : 'Écran associé · en attente de connexion'}</p>
          </div>
          <p>Vérifiez le rendu sur le téléviseur. Les horaires et les priorités restent modifiables dans Programmes.</p>
          <Button className="w-full" onClick={() => reset(true)}>Ajouter un écran avec la même playlist</Button>
          <Button className="w-full" variant="secondary" onClick={() => setOpen(false)}>Terminer</Button>
        </div> : <form onSubmit={submit} className="space-y-5">
          <div className="p-4 rounded-xl bg-blue-400/10 border border-blue-400/20">
            <strong>1 · Sur le téléviseur</strong>
            <p className="mt-1">Ouvrez le lecteur ADIDOM ou cette adresse dans un navigateur réservé à l’écran.</p>
            <p className="select-all mt-2 text-blue-400 break-all font-mono">{window.location.origin + url}</p>
          </div>
          <strong className="block">2 · Dans la console</strong>
          <fieldset disabled={saving} className="space-y-4">
            <label className="block">Code du téléviseur
              <input inputMode="numeric" autoComplete="off" placeholder="000 000" required
                className={field + ' text-2xl tracking-widest font-mono'} value={code}
                onChange={e => setCode(e.target.value.replace(/\D/g,'').slice(0,6))}/>
            </label>
            <label className="block">Nom du player
              <input className={field} maxLength={120} required placeholder="Ex. Buvette 01"
                value={name} onChange={e => setName(e.target.value)}/>
            </label>
            <label className="block">Site (facultatif)
              <select className={field} value={site} onChange={e => setSite(e.target.value)}>
                <option value="">Aucun site</option>
                {choices.data?.sites.map(s => <option key={s.id_site} value={s.id_site}>{s.site_name}</option>)}
              </select>
            </label>
            <label className="block">Playlist à diffuser en continu
              <select className={field} value={playlist} required onChange={e => setPlaylist(e.target.value)}>
                <option value="">Choisir une playlist publiée</option>
                {choices.data?.playlists.map(p =>
                  <option key={p.id_playlist} value={p.id_playlist}>{p.playlist_name}</option>)}
              </select>
            </label>
          </fieldset>
          {choices.isError && <p role="alert">Choix indisponibles. Vérifiez vos droits de programmation.</p>}
          {choices.data?.playlists.length === 0 && <p>Publiez d’abord une playlist avec du contenu.</p>}
          <button type="button" className="text-blue-400 underline" onClick={() => void choices.refetch()}>Actualiser les choix</button>
          {error && <p role="alert" className="text-red-400">{error}</p>}
          <Button type="submit" className="w-full" loading={saving}
            disabled={!selected || choices.isError || code.length !== 6 || !name.trim()}>Associer et diffuser</Button>
        </form>}
      </div>
    </Drawer>}
  </>
}
