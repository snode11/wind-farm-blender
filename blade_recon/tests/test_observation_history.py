"""Contours without image information never produce an accepted state."""
from pathlib import Path
import sys
import unittest

import numpy as np
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import recon


class ObservationHistoryTests(unittest.TestCase):
    def test_real_synthetic_contour_can_initialize_phase(self):
        from camera import build_rig
        from synth import render
        rotor=recon.Rotor(recon.TurbineConfig(n_sections=8,n_ring=8))
        cam=build_rig(rotor,back_m=150,down_m=0,yaw_step_deg=0,hfov_deg=60,vfov_deg=60,W=192,H=192)[1]
        _,mask=render(cam,rotor,np.array([80]+[0]*3+[3]*3+[0]*6),rotor.tpl.faces(),np.array([1.,0,0]),noise=0)
        fitter=recon.Fitter(rotor,[cam]);obs=[recon.Obs(mask)]
        x0=recon.PRIOR_MU.copy();x0[0]=recon.init_psi(fitter,obs)
        x,std,result=fitter.solve(obs,x0,x0,w_prior=0,max_nfev=150)
        self.assertTrue(result.success and result.reconstruction_valid)
        self.assertTrue(np.isfinite(std[0]))
        self.assertLess(abs(x[0]-80),2.)

    def test_empty_images_are_not_accepted_and_have_no_uncertainty(self):
        camera = recon.Camera.from_dict(dict(name='C1', W=64, H=64,
            K=[[50,0,32],[0,50,32],[0,0,1]], T_cv_from_world=[[1,0,0,0],[0,1,0,0],[0,0,1,200]]))
        fitter = recon.Fitter(recon.Rotor(recon.TurbineConfig(n_sections=4, n_ring=8)), [camera])
        obs = [recon.Obs(np.zeros((64,64), np.uint8))]
        x, std, result = fitter.solve(obs, recon.PRIOR_MU.copy(), recon.PRIOR_MU.copy())
        self.assertFalse(result.reconstruction_valid)
        self.assertEqual(result.reconstruction_status, 'no_observations')
        self.assertTrue(np.isnan(std).all())

    def test_contour_without_projected_image_information_is_not_accepted(self):
        camera = recon.Camera.from_dict(dict(name='C1', W=64, H=64,
            K=[[50,0,32],[0,50,32],[0,0,1]], T_cv_from_world=[[1,0,0,0],[0,1,0,0],[0,0,1,-1000]]))
        fitter = recon.Fitter(recon.Rotor(recon.TurbineConfig(n_sections=4,n_ring=8)), [camera])
        mask=np.zeros((64,64),np.uint8);mask[16:48,20:44]=255
        obs=[recon.Obs(mask)]
        self.assertTrue(obs[0].has)
        _,std,result=fitter.solve(obs,recon.PRIOR_MU.copy(),recon.PRIOR_MU.copy(),w_prior=0)
        self.assertFalse(result.reconstruction_valid)
        self.assertTrue(np.isnan(std[0]))

if __name__ == '__main__': unittest.main()
