# Terracer

Which terraces in downtown Helsinki are in the sun, and for how long? Pick a date and time, and Terracer draws the shadows on a map. The table under the map lists the terraces in view, each with a strip showing when it gets sun while the place is open. Move or zoom the map to change neighbourhood.

It covers 307 venues on the downtown peninsula, in Kallio and on Suomenlinna: 43 hand-checked Kallio bars, plus the bars, pubs, restaurants and cafes that OpenStreetMap tags with outdoor seating or that hold a city terrace permit, and a few added by hand.

<table>
  <tr>
    <td><img src="docs/screenshots/downtown.png" width="190" alt="The whole downtown peninsula with every terrace as a dot, ranked in the table below"></td>
    <td><img src="docs/screenshots/afternoon.png" width="190" alt="Shadow map above the list of bars at 17:00 in June"></td>
    <td><img src="docs/screenshots/map.png" width="190" alt="Full-screen map at golden hour with the time slider on a floating card"></td>
    <td><img src="docs/screenshots/date.png" width="190" alt="Date picker with a ribbon coloured by season"></td>
    <td><img src="docs/screenshots/dusk.png" width="190" alt="The app in its dark colours at dusk"></td>
  </tr>
</table>

Visitors can add what a beer, a long drink, a cider, a glass of wine and a coffee cost at a venue, when its happy hour is and what the drinks cost then, and vouch for what still holds. The first report shows at once, and a later change shows once a second visitor reports the same. While a happy hour is on at the chosen time, the list and the map show its price, and a frame on the venue's sun strip marks its hours. Visitors can also say that a venue has closed for good. A round button picks which drink's price the map and the list show. The page also counts how it is used, without cookies or anything that identifies a visitor.

The sun and shade are computed ahead of time by casting rays from each terrace towards the sun through the City of Helsinki's 3D mesh, every half hour on 27 dates through the year. The mesh dates from 2017, so buildings finished since then are added as boxes, with heights from the floor counts in the regional building register. Where a venue has a city terrace permit, the rays start from the permit's outline. Otherwise they start from the street next to the venue's map point, which is a guess.

The 3D model, building footprints, streets, water and terrace permits are open data from the City of Helsinki (CC BY 4.0). The building register and the tree canopy the map's trees are placed from are from HSY (CC BY 4.0), the venues and railway tracks are © OpenStreetMap contributors (ODbL), and sunshine and cloud forecasts come from the Finnish Meteorological Institute (CC BY 4.0). The computed data is in the repo, so `pixi install` and `pixi run app` are enough to run it.
