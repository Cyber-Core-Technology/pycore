// Poner al día la aplicación de este equipo AHORA, sin cerrar la sesión.
//
// El service worker ya se activa solo (`sw.ts`) y busca una versión nueva cada
// hora y al volver a la pestaña (`usePWA`); eso deja a un negocio hasta una
// hora con la versión vieja después de un despliegue. Esto es el atajo: pedirle
// al navegador que busque YA, esperar a que la versión nueva tome el control y
// recargar.
//
// **No borra nada.** Ni `localStorage` (la sesión), ni IndexedDB (la cola de
// ventas capturadas sin red): eso es lo que hace `/api/limpiar`, que es el
// último recurso y sí cierra la sesión. Recargar conserva todo menos lo que
// vive en memoria —el ticket que se está capturando—, y por eso la pantalla
// avisa antes si hay uno.
import { marcarVersionNueva } from '@/hooks/versionNueva'

const tieneSW = typeof navigator !== 'undefined' && 'serviceWorker' in navigator

const esperar = (ms: number) => new Promise<'plazo'>((r) => setTimeout(() => r('plazo'), ms))

/**
 * Busca una versión nueva sin recargar. Si la hay, el service worker nuevo toma
 * el control, `usePWA` lo marca y el router recarga en el siguiente cambio de
 * pantalla —que es un momento en el que no hay nada a medio capturar—.
 */
export async function buscarVersionNueva(): Promise<void> {
  if (!tieneSW) return
  try {
    const reg = await navigator.serviceWorker.getRegistration()
    await reg?.update()
  } catch {
    // Sin conexión `update()` rechaza: no es un error que haya que reportar.
  }
}

export type ResultadoActualizacion = 'recargando' | 'sin_conexion'

/** Busca la versión nueva, espera a que se active y recarga la página. */
export async function actualizarAhora(): Promise<ResultadoActualizacion> {
  if (!navigator.onLine) return 'sin_conexion'

  if (tieneSW) {
    try {
      const reg = await navigator.serviceWorker.getRegistration()
      if (reg) {
        await Promise.race([reg.update(), esperar(8000)])
        const nuevo = reg.installing ?? reg.waiting
        if (nuevo && nuevo.state !== 'activated') {
          // Tarda lo que tarde en bajar la versión nueva; con tope, para que
          // un equipo con mala señal no se quede esperando para siempre.
          await Promise.race([
            new Promise<void>((ok) => {
              nuevo.addEventListener('statechange', () => {
                if (nuevo.state === 'activated' || nuevo.state === 'redundant') ok()
              })
            }),
            esperar(20000),
          ])
        }
      }
    } catch {
      // Si la búsqueda falla se recarga igual: lo peor es seguir en lo mismo.
    }
  }

  marcarVersionNueva()
  window.location.reload()
  return 'recargando'
}
