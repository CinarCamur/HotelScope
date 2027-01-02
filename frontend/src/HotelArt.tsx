// Layered elevations with a repeating window grid and a recessed entrance.
export function HotelArt() {
  return <svg className="hotel-art" viewBox="0 0 480 460" aria-hidden="true">
    <defs>
      <pattern id="windows" width="16" height="24" patternUnits="userSpaceOnUse">
        <path fill="#70608e" d="M5 4h6v13H5z" />
      </pattern>
      <linearGradient id="moon" x2="0" y2="1">
        <stop stopColor="#b794f6" stopOpacity=".8" />
        <stop offset="1" stopColor="#b794f6" stopOpacity=".03" />
      </linearGradient>
    </defs>
    <circle cx="238" cy="226" r="184" stroke="#413951" fill="none" />
    <circle cx="238" cy="226" r="148" fill="url(#moon)" />
    <path fill="#282439" d="M0 346h25v-95h41v48h28v-85h42v173h182V251h34v33h24v-92h33v119h28v-52h43v155H0z"/>
    <g stroke="#cbb3ff">
      <path d="M61 121h16m-8-8v16m322-36h10m-5-5v10M435 161h18m-9-9v18M142 48h8m-4-4v8M20 209h8m-4-4v8"/>
      <path fill="#181622" d="M216 132v-24h16V76h16v32h16v24zm24-56V39"/>
      {[64, 128, 192, 288, 352].map((x, i) => {
        const y = [288, 216, 128, 216, 288][i]
        const width = i === 2 ? 96 : 64
        return <g key={x}>
          <rect x={x} y={y} width={width} height={404-y} fill="#181622" />
          <rect x={x+3} y={y+12} width={width-6} height={380-y} fill="url(#windows)" stroke="none" />
          <path d={`M${x} ${y+6}h${width}`} />
        </g>
      })}
      <path fill="#201c30" d="M184 404v-76h112v76zm-14-76v-9h140v9z"/>
      <path fill="#9178bd" d="M214 404v-39a26 26 0 0 1 52 0v39zm26 0v-65"/>
      <path d="M0 404h480m-351 10h222m-160 10h98" />
    </g>
    <path fill="#e1d1ff" d="M213 148h6v13h-6zm48 48h6v13h-6zm-112 48h6v13h-6zm176 24h6v13h-6zm-240 72h6v13h-6zm304-24h6v13h-6z"/>
  </svg>
}
