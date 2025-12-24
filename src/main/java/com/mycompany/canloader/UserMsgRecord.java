package com.mycompany.canloader;

import java.util.ArrayList;

public class UserMsgRecord implements UserConfig
{
	public static ArrayList<UserDeviceMsg> device = new ArrayList<UserDeviceMsg>();

	public static void RemoveAll()
	{
		device.clear();
	}

	public static int IsExistDevice()
	{
		if (device.size() == 0)
		{
			return (-1);
		}

		return (0);
	}

	/*
	 * 判断是否存在此设备
	 */
	public static int IsExist(UserDeviceMsg e)
	{
		for (int i = 0; i < device.size(); i++)
		{
			if (device.get(i).Net == e.Net && device.get(i).Ecu == e.Ecu)
			{
				return (0);
			}
		}

		return (-1);
	}

	/*
	 * 查询是否处于烧录准备
	 */
	public static int IsCanLoadReadyState(int net, int ecu)
	{
		if (ecu == 0xff)
		{
			for (int i = 0; i < device.size(); i++)
			{
				if (device.get(i).Net == net)
				{
					if ((device.get(i).RunState == e_CANLOADREADY_OK) && (device.get(i).RunModel == e_CANLOAD_MODEL))
					{
						return (0);
					}
					else
					{
						return (-1);
					}

				}

			}
		}
		else
		{
			for (int i = 0; i < device.size(); i++)
			{
				if (device.get(i).Net == net && device.get(i).Ecu == ecu)
				{
					if ((device.get(i).RunState == e_CANLOADREADY_OK) && (device.get(i).RunModel == e_CANLOAD_MODEL))
					{
						return (0);
					}
					else
					{
						return (-1);
					}

				}

			}
		}

		return (-2);
	}

	/*
	 * 查询是否处于烧录就绪
	 */
	public static int IsRecSectionMsg(int net, int ecu)
	{

		int Ready = 0;
		for (int i = 0; i < device.size(); i++)
		{
			if ((device.get(i).Net == net && ecu == 0xff) || (device.get(i).Net == net && device.get(i).Ecu == ecu))
			{
				if ((device.get(i).RunState != e_CANLOADPRE_OK) || (device.get(i).RunModel != e_CANLOAD_MODEL))
				{
					return (-1);
				}
				else
				{
					Ready++;
				}

			}
		}

		if (Ready > 0)
		{
			return (0);
		}

		return (-2);
	}

	/*
	 * 查询是否传输完成
	 */
	public static int IsCanTransmitOk(int net, int ecu)
	{
		int flashOk = 0;
		int deviceNum = 0;
		int transmitOk = 0;
		for (int i = 0; i < device.size(); i++)	
		{			
			if ((device.get(i).Net == net && ecu == 0xff) || (device.get(i).Net == net && device.get(i).Ecu == ecu))			
			{
				/*
				 * System.out.println("设备类型："+device.get(i).Net+" 设备号："
				 * +device.get(i).Ecu+" 模式："+device.get(i).RunModel +" 状态："
				 * +device.get(i).RunState);
				 */
				deviceNum++;
				if (device.get(i).RunState == e_CANLOADTRANSMIT_FAIL)// 传输失败
				{
					return (-1);
				}
				else if (device.get(i).RunState == e_CANLOADFLASH_FAIL)// 烧录失败
				{
					return (-2);
				}
				else if (device.get(i).RunState == e_CANLOADTRANSMITING)// 正在传输
				{
					return (-3);
				}
				else if (device.get(i).RunState == e_CANLOADPRE_OK)// 烧录就绪
				{
					return (-4);
				}

				if ((device.get(i).RunState == e_CANLOADFLASH_OK) && (device.get(i).RunModel == e_CANLOAD_MODEL))
				{
					flashOk++;
					// return (1);
				}

				if ((device.get(i).RunState == e_CANLOADTRANSMIT_OK) && (device.get(i).RunModel == e_CANLOAD_MODEL))
				{
					transmitOk++;
					// return(0);
				}
				//System.out.println("设备运行状态" + device.get(i).RunState);
				
				if(device.get(i).RunState == 10)
				{
					return 1;
				}
			}
		}

		if (deviceNum == flashOk)
		{
			return (1);
		}

		if (transmitOk == deviceNum)
		{
			return (0);
		}

		return (-5);
	}

	/*
	 * 判断是否允许开始烧录
	 */
	public static int IsAllowCanLoad()
	{
		for (int i = 0; i < device.size(); i++)
		{
			// if(device.get(i).RunModel !=)
		}

		return (0);
	}

	/*
	 * 更新所有的设备信息
	 */
	public static void Updata(UserDeviceMsg e)
	{
                //System.out.println("接收到设备信息: Net=" + e.Net + ", Ecu=" + e.Ecu + ", RunModel=" + e.RunModel);
                if (e.Net == 255)
                {
                    //System.out.println("忽略广播设备: Net=255, Ecu=" + e.Ecu);
                    return;
                
                }
		for (int i = 0; i < device.size(); i++)
		{
			if (device.get(i).Net == e.Net && device.get(i).Ecu == e.Ecu)
			{
				device.get(i).BootVersion = e.BootVersion;
				device.get(i).ProgrameVersion = e.ProgrameVersion;
				device.get(i).LoadingProcess = e.ProgrameVersion;
				device.get(i).RunModel = e.RunModel;
				device.get(i).RunState = e.RunState;
                                //System.out.println("设备更新后: Net=" + device.get(i).Net + ", Ecu=" + device.get(i).Ecu + ", RunModel=" + device.get(i).RunModel);
				return;
			}
		}
		device.add(e);
                //System.out.println("新增设备: Net=" + e.Net + ", Ecu=" + e.Ecu + ", RunModel=" + e.RunModel);
	}

	/*
	 * 判断所有设备是否都处于转发模式中
	 */
	public static int IsAllInTrasmitModel(int forwardType, int net, int ecu)
	{
		if (forwardType == 1)
		{
			for (int i = 0; i < device.size(); i++)
			{
				if (device.get(i).Net == net && device.get(i).Ecu == ecu && device.get(i).RunModel != e_TRANSMIT_MODEL)
				{
					return (-1);
				}
			}
		}
		else
		{
			for (int i = 0; i < device.size(); i++)
			{
				if (device.get(i).RunModel != e_TRANSMIT_MODEL)
				{
					return (-1);
				}
			}
		}
		return (0);
	}

	public static int IsRightNessToCanLoad()
	{
		for (int i = 0; i < device.size(); i++)
		{

		}
		return (0);
	}

	/*
	 * 判断所有设备是否都处于烧录模式
	 */
	public static int IsAllInCanLoading()
	{
		for (int i = 0; i < device.size(); i++)
		{
                        //System.out.println("检查设备运行模式: Net=" + device.get(i).Net + ", Ecu=" + device.get(i).Ecu + ", RunModel=" + device.get(i).RunModel);
			if (device.get(i).RunModel != e_CANLOAD_MODEL)
			{
				return (-1);
			}
		}
		return (0);
	}

	/*
	 * 判断同一设备类型的设备是否处于烧录模式
	 */
	public static int IsAllInCanLoading(int net)
	{
		for (int i = 0; i < device.size(); i++)
		{
			if (device.get(i).Net == net)
			{
				if (device.get(i).RunModel != e_CANLOAD_MODEL)
				{
					return (-1);
				}
			}
		}
		return (0);
	}

}
