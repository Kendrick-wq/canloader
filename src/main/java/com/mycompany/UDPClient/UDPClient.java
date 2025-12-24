package com.mycompany.UDPClient;

import com.mycompany.canloader.ConsoleCanLoader;
import com.mycompany.canloader.Log;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.InetSocketAddress;
import java.net.Socket;
import java.net.SocketAddress;
import java.net.UnknownHostException;
import java.text.SimpleDateFormat;

import com.mycompany.canloader.UserConfig;
import com.mycompany.canloader.UserExplainFile;
import com.mycompany.canloader.MessageType;

public class UDPClient extends Thread implements UserConfig
{
    public Socket socket = null;
    public InputStream rxMsg = null;
    public OutputStream txMsg = null;
    public udpUpdateCmd flashCmd = null;
    public boolean flashUpdataState = false; // 0:未烧录 1:正在烧录 2:烧录结束
    public int udpStep = 0;
    public int flashUpdatingSection = 0;
    public int readyflashSection = 0xff; // 已烧录完成的flash段号
    public int runmodel = 0;
    public int runstate = 0;
    public long StartTime;
    public int ReSendtime = 0;
    public int ReadyStartIndex = 0;
    private String deviceIp = "";
    private int devicePort = 0;

    private SimpleDateFormat sdf = new SimpleDateFormat("yyyy-MM-dd HH:mm:ss.SSS");
    
    private final ConsoleCanLoader consoleLoader; // 添加成员变量
    
    // 修改构造函数接收参数
    public UDPClient(ConsoleCanLoader consoleLoader) {
        udpStep = 0;
        flashUpdatingSection = 0;
        readyflashSection = 0;
        this.consoleLoader = consoleLoader;
        StartTime = System.currentTimeMillis(); 
    }

    public void flashUpdataStart()
    {
        if (flashUpdataState == true)
        {
            return;
        }

        if (UserExplainFile.Flash_SectionNum <= 0)
        {
            return;
        }
        Log.getInstance().info("tcp client : 启动烧录任务. ");
        readyflashSection = 0xff;
        udpStep = 0;
        flashUpdatingSection = 0;
        flashUpdataState = true;
        StartTime = System.currentTimeMillis();
        ReSendtime = 0;
    }

    public void flashUpdataStop()
    {
        if (flashUpdataState == false)
        {
            return;
        }
        udpStep = 0;
        flashUpdatingSection = 0;
        flashUpdataState = false;
    }

    public int IsReady()
    {
        if (socket == null)
        {
            return (-1);
        }

        if (socket.isClosed() == true)
        {
            return (-1);
        }

        if (socket.isConnected() == false)
        {
            return (-1);
        }

        return (0);
    }

    public int Close()
    {
        try
        {
            rxMsg.close();
            txMsg.close();
            socket.close();
        }
        catch (IOException e)
        {
            // TODO Auto-generated catch block
            e.printStackTrace();
            return (-1);
        }

        return (0);
    }

    public int Connect(String ip, int Port)
    {
        try
        {
            SocketAddress addr = new InetSocketAddress(ip, Port);
            socket = new Socket();
            socket.connect(addr, 2000);
            rxMsg = socket.getInputStream();
            txMsg = socket.getOutputStream();
            flashCmd = new udpUpdateCmd(txMsg);
            
            this.deviceIp = ip;
            this.devicePort = Port;
        }
        catch (UnknownHostException e)
        {
            // TODO Auto-generated catch block
            e.printStackTrace();
            return (-1);
        }
        catch (IOException e)
        {
            // TODO Auto-generated catch block
            Log.getInstance().error_e("连接失败 - IP: " + ip + ", Port: " + Port, e);
            e.printStackTrace();
            return (-1);
        }
        return (0);
    }

    public int last_net = 0xffffff;
    public int last_ecu = 0xfffff;
    public int last_runmodel = 0xffffff;
    public int last_runstate = 0xffffff;
    public int last_soft_version = 0xffffff;
    public int last_boot_version = 0xffffff;

    public void TcpMsgDeal(byte[] data, int length)
    {
        int pro_length = 0;
        int next_start = 0;
        int sqe_flag = 0;
        int pro_flag = 0;
        int slave = 0;
        int funcode = 0;
        int net = 0;
        int ecu = 0;
        int boot_version = 0;
        int soft_version = 0;

        while (next_start < length)
        {
            sqe_flag = ((data[0 + next_start] & 0xff) << 8) | (data[1 + next_start] & 0xff);
            pro_flag = ((data[2 + next_start] & 0xff) << 8) | (data[3 + next_start] & 0xff);
            pro_length = ((data[4 + next_start] << 8) & 0xff) | (data[5 + next_start] & 0xff);
            slave = data[6 + next_start] & 0xff;
            funcode = data[7 + next_start] & 0xff;

            if (sqe_flag != 37)
            {
                Log.getInstance().error("TCPClient:不能识别的地址");
            }

            if (pro_flag != 0x1324)
            {
                Log.getInstance().error("TCPClient:非CAN烧录协议！：" + pro_flag);
                return;
            }

            switch (funcode)
            {
            case 0x03:
                net = ((data[9 + next_start] & 0xff) << 8) | (data[10 + next_start] & 0xff);
                ecu = ((data[11 + next_start] & 0xff) << 8) | (data[12 + next_start] & 0xff);
                runmodel = ((data[13 + next_start] & 0xff) << 8) | (data[14 + next_start] & 0xff);
                runstate = ((data[15 + next_start] & 0xff) << 8) | (data[16 + next_start] & 0xff);
                soft_version = ((data[17 + next_start] & 0xff) << 8) | (data[18 + next_start] & 0xff);
                boot_version = ((data[19 + next_start] & 0xff) << 8) | (data[20 + next_start] & 0xff);

                last_net = net;
                last_ecu = ecu;
                last_boot_version = boot_version;
                last_runmodel = runmodel;
                last_runstate = runstate;
                last_soft_version = soft_version;
                
                consoleLoader.updateNetLoadDeviceTable(this.deviceIp, this.devicePort, last_boot_version, last_soft_version,
                                                runmodel, runstate, 3);
                break;

            default:
                break;
            }
            next_start = next_start + pro_length + 6;
        }
    }

    public Boolean IsUpdate()
    {
        return (flashUpdataState);
    }

    public int last_time = 0;
    public int last_pro = 0;
    public int last_flashUpdatingSection = 0;
    public int last_ReSendtime = 0;

    public void UpdataflashTask() throws InterruptedException
    {
        int tempResult = 0;

        int offset = 1024;

        if ((runmodel != e_CANLOAD_MODEL) || (runstate == e_CANLOADFLASH_FAIL))
        {
            Log.getInstance().error("TCP Client:系统不处于烧录模式，关闭烧录线程");
            flashUpdataStop();
            return;
        }

        long Curtime = System.currentTimeMillis();
        int time = (int) (Curtime - StartTime)/1000;
        int pro = (flashUpdatingSection+1)*100 / UserExplainFile.Flash_SectionNum;

        if(last_time != time || last_pro != pro || last_flashUpdatingSection != flashUpdatingSection || last_ReSendtime != ReSendtime)
        {
            last_time = time;
            last_pro = pro;
            last_flashUpdatingSection = flashUpdatingSection;
            last_ReSendtime = ReSendtime;
            
            // 更新烧录进度
            updateTcpLoadingState(this.deviceIp,this.devicePort,last_flashUpdatingSection + 1, last_ReSendtime, last_time, last_pro);
        }
        
        //System.out.println("Time=" + sdf.format(System.currentTimeMillis()) + "  RunStep:" + udpStep + ",RunState:" + Integer.toString(runstate & 0xff));
        switch (udpStep)
        {
        case 0:
            udpStep = 1;
            tempResult = flashCmd.SendSectionMsg(UserExplainFile.flash_Data[flashUpdatingSection].StartAddress, UserExplainFile.flash_Data[flashUpdatingSection].SectionDataNum, UserExplainFile.flash_Data[flashUpdatingSection].CRC);

            ReadyStartIndex = 0;
            break;
        case 1:
            tempResult = flashCmd.SendBoardMessage();// 发送状态查询报文
            udpStep = 2;
            break;
        case 2:
            if (runstate == e_CANLOADPRE_OK) // 准备就绪状态
            {
                udpStep = 3;
            }
            else
            {
                ReSendtime++;
                udpStep = 0;
            }
            break;

        case 3:
            if (UserExplainFile.flash_Data[flashUpdatingSection].SectionDataNum >= offset + ReadyStartIndex)
            {
                tempResult = flashCmd.SendflashMsg(ReadyStartIndex, offset, UserExplainFile.flash_Data[flashUpdatingSection].data);
                ReadyStartIndex += offset;
            }
            else
            {
                int leftflashData = 0;

                leftflashData = UserExplainFile.flash_Data[flashUpdatingSection].SectionDataNum - ReadyStartIndex;
                if (leftflashData > 0)
                {
                    tempResult = flashCmd.SendflashMsg(ReadyStartIndex, leftflashData, UserExplainFile.flash_Data[flashUpdatingSection].data);
                }
                udpStep = 4;
                ReadyStartIndex = 0;
            }
            break;
        case 4:
            tempResult = flashCmd.SendBoardMessage();// 发送状态查询报文
            udpStep = 5;
            break;

        case 5:
            if (runstate == e_CANLOADTRANSMITING)
            {
                udpStep = 6;
            }
            else
            {
                try {
                    sleep(500);
                } catch (InterruptedException e) {
                    // TODO Auto-generated catch block
                    e.printStackTrace();
                }

                if(runstate == e_CANLOADTRANSMITING){
                    udpStep = 6;
                    break;
                }
                //System.out.println("RunStep:" + udpStep + ",RunState:" + Integer.toString(runstate & 0xff));
                ReSendtime++;
                udpStep = 3;
            }
            break;

        case 6:
            if (flashUpdatingSection + 1 >= UserExplainFile.Flash_SectionNum)
            {
                // 结束符
                tempResult = flashCmd.SendUpdataComplete(0xff);
                sleep(3000);
            }
            else
            {
                // 单段结束符
                tempResult = flashCmd.SendUpdataComplete(0x01);
            }
            udpStep = 10;

                break;
        case 10:
            tempResult = flashCmd.SendBoardMessage();// 发送状态查询报文
            udpStep = 7;
            break;

        case 7:
            if (runstate == e_CANLOADTRANSMIT_OK /*||runstate ==4 ||runstate==5 ||runstate ==6*/) /* 更新成功 */
            {
                // if(flashUpdatingSection>UserExplainFile.Flash_SectionNum-1)
                // {
                // udpStep=8;
                // }
                // else
                {
                    flashUpdatingSection++;
                    udpStep = 0;
                }

            }
            else if (runstate == e_CANLOADTRANSMIT_FAIL) /* 重新发送数据域 */
            {
                ReSendtime++;
                Log.getInstance().warn("STAT:Error:Failed Transmission failed, retrying...");
                udpStep = 3;
            }
            else if (runstate == e_CANLOADFLASH_FAIL) /* flash更新失败 */
            {
                Log.getInstance().error("STAT:Error:Failed Burning failed, need to reflash firmware");
                flashUpdataStop();
            }
            else if (runstate == e_CANLOADFLASH_OK) /* 更新完成 */
            {
                udpStep = 8;
            }
            else if (runstate == e_CANLOADTRANSMITING)
            {
                udpStep = 6;
            }
            else
            {
                Log.getInstance().error("STAT:Error:Failed Burning failed, need to reflash firmware");
                flashUpdataStop();
            }
            break;
        case 8:
            Log.getInstance().info("STAT:Info:Upgrade succeeded");
            udpStep = 0;
            flashUpdatingSection = 0;
            flashUpdataState = false;
            return;
        case 9:
            break;
        default:
            break;
        }

        if (tempResult != 0) // 数据发送失败，则不再进行烧录，同时关闭连接
        {
            flashUpdataState = false;
            Log.getInstance().info("TCP连接发送数据失败");
            Close();
        }
    }
    
    private int progressValue; // 烧录进度百分比
    private int lastPrintedProgress; // 上次打印的进度百分比，用于避免重复打印
    private String statusMessage; // 当前状态消息
    private void updateTcpLoadingState(String ip, int port, int section, int retries, int time, int progress) {
    progressValue = progress; // 更新进度
       
       if (progressValue != lastPrintedProgress) { // 检查进度是否变化
            lastPrintedProgress = progressValue; // 更新上次打印进度
            statusMessage = String.format(
                "SHOW_NET_PROCESS:load_progress: %d | Retries: %d | Time: %d s | Ip: %s | Port: %d ",
                progressValue, retries, time, ip, port
            );
            Log.getInstance().info(statusMessage);
        }
    }

    private boolean isRun = true;

    @Override
    public void run()
    {
        byte[] readbuf = new byte[2048];
        int readbuflength = 0;
        
        if (socket == null || rxMsg == null) {
            Log.getInstance().error("未建立连接，线程退出");
            return;
        }

        Log.getInstance().info("TCP Client:开始启动以太网线程...");
        
        while (isRun)
        {
            try
            {
                if (rxMsg.available() != 0)// 读取发送的信息
                {
                    readbuflength = rxMsg.read(readbuf);
                    TcpMsgDeal(readbuf, readbuflength);
                }
            }
            catch (IOException e1)
            {
                // TODO Auto-generated catch block
                e1.printStackTrace();
                return;
            }

            int sleeptime = 0;

            //开始烧录
            if (flashUpdataState == true)
            {
                try {
                    UpdataflashTask();
                } catch (InterruptedException e) {
                    // TODO Auto-generated catch block
                    e.printStackTrace();
                }
                sleeptime = 20;
            }
            else
            {
                flashCmd.SendBoardMessageAll();
                sleeptime = 500;
            }

            try
            {
                sleep(sleeptime);
            }
            catch (InterruptedException e)
            {
                // TODO Auto-generated catch block
                e.printStackTrace();
                return;
            }
        }
    }

    public void stopThread()
    {
        isRun = false;
    }
}
