#####################################################################
#                           PyRocket								#
# 2D Regenertive Cooling Simulation for Bipropellant Rocket Engines #
#                                                                   #
# Creator:  Joanthan Neeser                                         #
# Date:     15.12.2022                                              #
# Version:  2.3  													#
# License:	GNU GENERAL PUBLIC LICENSE V3							#                                          
#####################################################################

import numpy as np
from matplotlib import pyplot as plt
from matplotlib.tri import Triangulation
from matplotlib.collections import LineCollection
from matplotlib.colors import to_rgb
from matplotlib.lines import Line2D
from matplotlib.ticker import MaxNLocator, MultipleLocator
from mpl_toolkits.axes_grid1 import make_axes_locatable

from .section_mesh import get_section_mesh


class HeatEquationSolver():
    """[Summary]
    2D transient thermal sim of the chamber wall cross section. Assumes zero flux boundary conditions at the points of symmetry.
    Steady state is reached when the difference between temperatures at subsequent time steps is lower than a tolerance. 
    Settings object is used to pass informatiion about mesh resolution, time step etc. 
    Class is created for each section of the chamber, creates a mesh, sets boundary condtions and solves a 2D heat equation. 
    Information from the previous time step is used for updating the boundary conditions and thermal conductivity of the material.
    The thermal diffusivity is assumed constant with temperature.
    The heat equation is solved with finite volumes on the triangles of the mesh: T are the temperatures of the cells, T_f those of the faces
    between them (see SectionMesh). The discretisation is the one of FiPy, which was used before, without its overhead.
    """
    def __init__(self, idx, gas, material, cooling_geometry, halpha_func, halpha_c_func, q_rad, coolant_temperature, ambient_temperature, path, settings, boiling_func=None, film=None):
        self.idx              = idx                      # location along the chamber contour
        self.gas              = gas                      # isentropic gas object
        self.material         = material                 # material object
        self.cooling_geometry = cooling_geometry         # cooling channel geometry object                    
        self.halpha_func      = halpha_func              # hot gas side heat transfer coefficient function pointer
        self.halpha_c_func    = halpha_c_func            # coolant side heat transfer coefficient function pointer
        self.boiling_func     = boiling_func             # coolant side heat flux with nucleate boiling function pointer, None for forced convection only
        self.q_rad            = q_rad                    # radiative heat flux [W/m^2]
        self.T_c              = coolant_temperature      # coolant temperature [K]
        self.T_amb            = ambient_temperature      # ambient temperature around the thruster [K]
        self.settings         = settings
        self.path             = path                     # folder path for figures
        self.film             = film                     # film cooling object, only used for the figures; None or False without film cooling
        self.boltzmann        = 5.67e-8			         # stefan boltzmann constant


    def heat_trans_coeffs(self, mesh, T_f):
        # determine boundary heat transfer coefficients for coolant and chamber side, from the mean temperature of each wall
        self.halpha, self.T_hg = self.halpha_func(np.mean(T_f[mesh.walls["ChamberWall"]]), self.idx)
        self.halpha_c_bottom   = self.halpha_c_func(np.mean(T_f[mesh.walls["CoolantBottomWall"]]), self.idx, 'bottom')            # wall temperature for the viscosity correction in the halpha_c function (if applicable)
        self.halpha_c_top      = self.halpha_c_func(np.mean(T_f[mesh.walls["CoolantTopWall"]]), self.idx, 'top')
        self.halpha_c_side     = self.halpha_c_func(np.mean(T_f[mesh.walls["CoolantSideWall"]]), self.idx, 'side')


    def coolant_walls(self, mesh, T_f):
        # Heat transfer coefficient and coolant temperature of the boundary condition q = h * (T - T_c) for the faces at the cooling channel walls,
        # zero for all other faces. With nucleate boiling the heat flux is not linear in the wall temperature:
        # the boiling curve is replaced by its tangent at T, so that updating the boundary condition between two solves is a Newton iteration
        h   = np.zeros(len(T_f))
        T_c = np.zeros(len(T_f))

        for wall, halpha_c in (("CoolantBottomWall", self.halpha_c_bottom), ("CoolantTopWall", self.halpha_c_top), ("CoolantSideWall", self.halpha_c_side)):
            h[mesh.walls[wall]]   = halpha_c
            T_c[mesh.walls[wall]] = self.T_c

        if self.boiling_func is not None:
            walls      = np.nonzero(h > 0)[0]
            q, dq_dT   = self.boiling_func(T_f[walls], h[walls])
            h[walls]   = dq_dT
            T_c[walls] = T_f[walls] - q / dq_dT

        return h, T_c


    def boundary_coefficients(self, mesh, T_f):
        # The boundary conditions k * dT/dn = h * (T_ref - T) + q as heat sources of the cells at the wall, implicit in the wall temperature,
        # so the solution can not oscillate. Returns h and h * T_ref + q at the faces, zero for faces inside the wall, and the thermal
        # conductivity at all faces. Everything that depends on the temperature (heat transfer coefficients, thermal conductivity,
        # radiation to ambient) is evaluated with the current temperature field
        chamber = mesh.walls["ChamberWall"]
        outer   = mesh.walls["OuterWall"]

        self.heat_trans_coeffs(mesh, T_f)

        k     = self.material.k(T_f)                           # thermal conductivity of the material (dependent on temperature)
        h, T_ref = self.coolant_walls(mesh, T_f)               # heat transfer coefficient and temperature of the gas or coolant at the boundary, zero for faces inside the wall
        q     = np.zeros(len(T_f))                             # heat flux which does not depend on the wall temperature

        h[chamber], T_ref[chamber], q[chamber] = self.halpha, self.T_hg, self.q_rad

        # radiation boundary condition on the outside wall, written as a heat transfer coefficient
        h[outer]     = self.boltzmann * self.material.eps * (T_f[outer]**2 + self.T_amb**2) * (T_f[outer] + self.T_amb)
        T_ref[outer] = self.T_amb

        return h, h * T_ref + q, k


    def steady_state(self, mesh, T):
        # Solves the steady state temperature field directly, without marching in time. The boundary conditions are updated
        # between the solves until the temperature field stops changing
        for step in range(self.settings.max_iter):
            h, hT, k  = self.boundary_coefficients(mesh, mesh.face_values(T))
            T_old     = T
            T         = mesh.solve(k, h, hT)
            self.diff = np.max(np.abs(T - T_old))

            # safety net for boiling curves with kinks (beyond the CHF), which can make the update cycle between two states: under-relaxed after
            # 100 iterations. The termination criterion stays on the full update, so converged results do not depend on it
            if step >= 100:
                T = T_old + 0.3 * (T - T_old)

            if self.settings.print_result:
                print('iteration: ', step + 1, '	T max: ', round(float(np.max(T)), 3), ' [K]')

            # termination critera when the temperature field does not change anymore
            if self.diff < self.settings.tolerance:
                break

        else:
            print('No convergence reached after ', self.settings.max_iter, ' iterations. Error of last iteration is ', self.diff)

        return T


    def wall_temperatures(self, mesh, T, T_f):
        # Temperatures for the wall stress analysis: temperature difference through the inner wall at the centre line of the cooling channel
        # and the mean temperatures of the inner wall, the ribs between the channels and the outer wall, with their cross section areas
        def centre_line(wall):
            # the centre line of the cooling channel is the symmetry line of the mesh at x = 0
            faces = mesh.walls[wall]
            return float(T_f[faces[np.argmin(np.abs(mesh.face_centres[faces, 0]))]])

        self.T_wall_hot  = centre_line("ChamberWall")
        self.T_wall_cold = centre_line("CoolantBottomWall")

        r = np.hypot(mesh.cell_centres[:, 0], mesh.cell_centres[:, 1])
        A = mesh.cell_areas

        r_i   = self.cooling_geometry.geom[self.idx, 1] + self.cooling_geometry.t_w_i[self.idx]      # inner radius of the cooling channels
        r_o   = r_i + self.cooling_geometry.h_c[self.idx]                                            # outer radius of the cooling channels
        inner = r <= r_i
        outer = r >= r_o
        rib   = ~inner & ~outer

        self.A_inner, self.A_rib, self.A_outer = (float(np.sum(A[part])) for part in (inner, rib, outer))
        self.T_inner, self.T_rib, self.T_outer = (float(np.sum(T[part] * A[part]) / np.sum(A[part])) for part in (inner, rib, outer))


    def transient(self, mesh, T):
        # Marches in time from ambient temperature up to the run time. The boundary conditions are implicit in the wall temperature as in
        # the steady state and are updated every time step, so long time steps can not make the solution oscillate. The time step grows
        # from its initial value by the factor adaptive_up to at most 1/50 of the run time, the last step ends exactly at the run time.
        # The heat capacity is constant, the thermal conductivity depends on the temperature
        dt_max = self.settings.run_time / 50
        dt     = self.settings.time_step
        time   = 0

        while time < self.settings.run_time - 1e-12:
            dt = min(dt, dt_max, self.settings.run_time - time)
            h, hT, k = self.boundary_coefficients(mesh, mesh.face_values(T))
            T     = mesh.solve(k, h, hT, self.material.rho * self.material.Cp / dt, T)
            time += dt
            dt   *= self.settings.adaptive_up

            if self.settings.print_result:
                print('time: ', round(time, 3), ' [s]	T max: ', round(float(np.max(T)), 3), ' [K]')

        return T


    def vertex_field(self, mesh, T):
        # temperature field of the section on the mesh vertices: vertex coordinates [m], triangle vertex ids of each cell and the cell values
        # averaged onto the vertices, so the field can be shaded smoothly
        tri    = mesh.triangles
        vx, vy = mesh.vertices.T
        counts = np.bincount(tri.ravel(), minlength=len(vx))
        T_vertex = np.bincount(tri.ravel(), weights=np.repeat(T, 3), minlength=len(vx)) / np.maximum(counts, 1)

        return vx, vy, tri, T_vertex


    def plot_section(self, mesh, T, cmap='magma'):
        vx, vy, tri, T_vertex = self.vertex_field(mesh, T)

        # mirror about the symmetry plane at x = 0 to show the full cooling channel, then add the facing half
        # of each neighbouring channel by rotating about the chamber axis by one channel pitch, in [mm]
        pitch = self.cooling_geometry.psi_c[self.idx] + self.cooling_geometry.psi_w[self.idx]
        rotate = lambda x, y, a: (np.cos(a) * x + np.sin(a) * y, -np.sin(a) * x + np.cos(a) * y)
        copies = [(vx, vy), (-vx, vy), rotate(-vx, vy, pitch), rotate(vx, vy, -pitch)]
        vx, vy = 1000 * np.concatenate([c[0] for c in copies]), 1000 * np.concatenate([c[1] for c in copies])
        tri = np.vstack([tri + i * len(T_vertex) for i in range(len(copies))])
        T_vertex = np.tile(T_vertex, len(copies))

        fig, ax = plt.subplots()
        plot = ax.tripcolor(Triangulation(vx, vy, tri), T_vertex, shading='gouraud', cmap=cmap)
        ax.set_aspect('equal')
        ax.set_xlabel('x [mm]')
        ax.set_ylabel('y [mm]')
        # use the same tick spacing on both axes, sized to fit the shorter (y) axis
        tick_step = np.diff(MaxNLocator(nbins=3, steps=[1, 2, 5, 10]).tick_values(vy.min(), vy.max()))[0]
        ax.xaxis.set_major_locator(MultipleLocator(tick_step))
        ax.yaxis.set_major_locator(MultipleLocator(tick_step))
        divider = make_axes_locatable(ax)
        fig.colorbar(plot, cax=divider.append_axes('right', size='3%', pad=0.1), label='Temperature [K]')
        self.plot_tracker(divider.append_axes('bottom', size='45%', pad=0.6))
        fig.savefig(self.path + "/" + str(self.idx) + ".png", bbox_inches='tight')
        plt.close(fig)

    def plot_tracker(self, ax):
        # small outline of the chamber contour with the position of this section along it, in [mm]
        x, r = 1000 * self.cooling_geometry.geom[:, 0], 1000 * self.cooling_geometry.geom[:, 1]
        x_s, r_s = x[self.idx], r[self.idx]

        ax.fill(np.concatenate((x, x[::-1])), np.concatenate((r, -r[::-1])), facecolor='0.92', edgecolor='0.5', linewidth=1)

        if self.film:
            # gaseous film along the wall, fading out with its effectiveness
            segments = [np.column_stack((x[i:i+2], sign * r[i:i+2])) for i in range(len(x) - 1) for sign in (1, -1)]
            colors   = [(*to_rgb('tab:cyan'), float(eta)) for eta in np.repeat(self.film.eta[:-1], 2)]
            ax.add_collection(LineCollection(segments, colors=colors, linewidth=3, capstyle='butt', clip_on=False))

            # liquid film from each ring of ports to where the wall falls dry
            for (idx, *_), x_dry in zip(self.film.ports, self.film.x_dry):
                x_l = np.append(x[(x >= x[idx]) & (x < 1000 * x_dry)], 1000 * x_dry)
                r_l = np.interp(x_l, x, r)
                for sign in (1, -1):
                    ax.plot(x_l, sign * r_l, color='tab:blue', linewidth=3, solid_capstyle='butt', clip_on=False)

            ax.legend(handles=[Line2D([], [], color='tab:blue', linewidth=3, label='Liquid film'),
                               Line2D([], [], color='tab:cyan', linewidth=3, label='Gaseous film')],
                      fontsize=7, frameon=False, loc='center left', bbox_to_anchor=(1.0, 0.5))
        ax.plot([x_s, x_s], [-r_s, r_s], color='0.5', linewidth=0.8, linestyle='--')
        ax.plot(x_s, r_s, 'o', color='tab:red', markersize=5, clip_on=False)
        beta = np.degrees(self.cooling_geometry.beta[self.idx])
        ax.text(x_s, -np.max(r), 'x = %.1f mm' % x_s + (', helical channels at %.0f deg, section perpendicular to the channel' % beta if beta > 0 else ''),
                fontsize=8, va='top', ha='center')
        ax.set_aspect('equal')
        ax.axis('off')

    def run_sim(self):
        # generate mesh
        mesh = get_section_mesh(self.settings.cell_size, self.idx, self.cooling_geometry)
        # intial guess
        T = np.full(mesh.n_cells, float(self.T_amb))

        # the steady state is solved directly, time stepping is only used if a run time is set
        if self.settings.run_time == 'steady_state':
            T = self.steady_state(mesh, T)
        else:
            T = self.transient(mesh, T)

        # boundary conditions of the final temperature field, used for the results below
        T_f = mesh.face_values(T)
        self.heat_trans_coeffs(mesh, T_f)
        h, T_c = self.coolant_walls(mesh, T_f)

        chamber, outer      = mesh.walls["ChamberWall"], mesh.walls["OuterWall"]
        top, bottom, side   = (mesh.walls[wall] for wall in ("CoolantTopWall", "CoolantBottomWall", "CoolantSideWall"))
        coolant             = np.concatenate((top, bottom, side))

        self.outer_wall_temp   = max(T_f[outer])
        self.inner_wall_temp   = max(T_f[chamber])
        self.coolant_wall_temp = max(T_f[coolant])

        # heat fluxes through the walls [W/m^2]: into the coolant, from the hot gas including radiation, and radiation to ambient
        q = np.abs(h * (T_f - T_c))
        self.q_c_top    = q[top]
        self.q_c_bottom = q[bottom]
        self.q_c_side   = q[side]
        self.q_chamber  = np.abs(self.halpha * (self.T_hg - T_f[chamber]) + self.q_rad)
        self.q_outer    = np.abs(self.boltzmann * self.material.eps * (T_f[outer]**4 - self.T_amb**4))

        # highest local heat flux into the coolant, in the corner of the channel. It depends on the mesh and is only saved for information
        self.q_c_max = float(max(q[coolant]))

        # total coolant side heat transferred [W/m]
        A        = mesh.face_lengths
        self.Q_c = 2 * float(np.sum(q[coolant] * A[coolant]))

        # mean heat flux into the coolant at the bottom of the channel, the wall above the hot gas side, which is compared with the critical heat flux
        self.q_c_bottom_mean = float(np.sum(q[bottom] * A[bottom]) / np.sum(A[bottom]))

        self.wall_temperatures(mesh, T, T_f)
        self.field = self.vertex_field(mesh, T)            # temperature field of the section, saved for the 3D plot

        if self.settings.save_fig:
            # save section temperature profile
            self.plot_section(mesh, T)

        if self.settings.log_thermocouples:
            # log temperature value at thermocouple locations for validation purposes
            if self.idx in self.settings.thermocouples[:,0]:

                # find which thermocouple is nearest
                TC = np.where(self.idx == self.settings.thermocouples[:,0])[0][0]

                def closest_node(node, nodes):
                    #determine link between TC position and mesh nodes
                    dist = (nodes - node)**2
                    return np.argmin(dist)
                
                # get x position in this section mesh
                wall   = mesh.walls["SideWall"]
                x_mesh = closest_node(self.settings.thermocouples[TC, 1], mesh.face_centres[wall, 0])
                print('Thermocouple location:    ', self.idx)
                self.T_TC = T_f[wall][x_mesh]
                print('Thermocouple temperature: ', self.T_TC)
		
		
		
if __name__ == "__main__":

    import config
    import os
	
    try:
        os.mkdir('TestSectionThermalSim')
    except:
        pass
		
    def halpha_func(T, idx):
        return 1600, 2400

    def halpha_c_func(T, idx, wall=None):
        return 1113

    q_rad = 0
    T_c = 288
    T_amb = 288
    idx = 1
	
    solver = HeatEquationSolver(
        idx,
        config.gas,
        config.material,
        config.cooling_geom,
        halpha_func,
        halpha_c_func,
        q_rad,
        T_c,
        T_amb,
        path='TestSectionThermalSim',
        settings=config.settings
    )

    solver.run_sim()

